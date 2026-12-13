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
    r"\b(?:step[\s-]*by[\s-]*step|steps?\s+by\s+steps?|walk\s+me\s+through|more\s+details?|"
    r"tell\s+me\s+more(?:\s+about)?|tell\s+me\s+about|overview\s+of|describe|what\s+is|what\s+are|"
    r"explain(?:ation)?|how\s+(?:does|do|can)\s+.+?\s+(?:work|calculate|estimate|use|show)|how\s+it\s+works|"
    r"what\s+(?:does|do)\s+.+?\s+(?:do|show|calculate|use))\b",
    re.IGNORECASE,
)
_FOLLOW_UP_CUES = re.compile(
    r"\b(?:what if|why|what happens|what does that|how is that|does that|can it|"
    r"tell me more|what do you mean|and then|what about)\b",
    re.IGNORECASE,
)


def is_navigation_question(
    question: str, history: list[dict[str, str]] | None = None
) -> bool:
    """Return true for product-navigation or workflow questions."""
    clean_question = str(question or "").strip()
    if _DIRECT_NAVIGATION_CUES.search(clean_question):
        return True
    topic = _choose_topic(clean_question)
    history_topic = _history_topic(history)
    topic_from_history = topic == "overview" and history_topic != "overview"
    if topic_from_history:
        topic = history_topic
    has_follow_up = topic_from_history and bool(_FOLLOW_UP_CUES.search(clean_question))
    if topic == "overview":
        return False
    if not (
        _WORKFLOW_CUES.search(clean_question)
        or _DETAIL_REQUEST_CUES.search(clean_question)
        or has_follow_up
    ):
        return False
    if topic == "bom":
        return bool(re.search(r"\b(upload|revision|new analysis|create a bom|bom analyzer)\b", clean_question, re.IGNORECASE)) or has_follow_up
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
    if re.search(r"\b(supply risk|scenario|lead time scenario|inventory shortfall|stock reduction|build capacity)\w*\b", value):
        return "supply"
    if re.search(r"\b(procurement|sourcing|supplier stock|supplier quote|quantity break|unit price)\w*\b", value):
        return "procurement"
    if re.search(r"\b(portfolio|across (?:my|the) boms|multiple boms)\b", value):
        return "portfolio"
    if re.search(r"\b(component impact|where.?used|design impact)\w*\b", value):
        return "impact"
    if re.search(r"\b(plan|billing|subscription|account settings|workspace settings|preferences)\w*\b", value):
        return "settings"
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


_WORKFLOW_GUIDANCE = {
    "bom": (
        "To analyze a BOM or add a revision:\n\n"
        "1. Open BOM Analyzer and choose a new BOM or an existing project that needs another revision.\n"
        "2. Enter the project and revision details, then upload the BOM as CSV or XLSX.\n"
        "3. Map the uploaded columns to fields such as manufacturer part number, manufacturer, and quantity. Review the preview and resolve missing or ambiguous values instead of guessing.\n"
        "4. Run the analysis and save the revision. Cadivor creates a report tied to that revision.\n"
        "5. Review the report's component identity, supplier evidence, risk, and any gaps. Use that saved report for downstream workspaces and report-grounded Q&A.\n\n"
        "If you change the source BOM later, upload it as another revision so the earlier analysis remains available."
    ),
    "reports": (
        "To review or export a BOM report:\n\n"
        "1. Open Reports and choose the saved BOM and revision you want to review.\n"
        "2. Check component findings, risk flags, supplier evidence, missing data, and the evidence dates. Each report represents the saved analysis for that revision.\n"
        "3. Choose the report format that fits your review, such as PDF, Excel, or CSV, and download it.\n"
        "4. If you need newer supplier evidence or changed BOM data, refresh or reanalyze through the relevant workflow and save a new analysis/revision before exporting again.\n\n"
        "An export reflects the saved analysis; it is not a live quote or a supplier refresh."
    ),
    "replacement": (
        "To investigate a replacement:\n\n"
        "1. Open Find a replacement from the flagged component or enter its exact manufacturer part number; add the manufacturer when needed to disambiguate it.\n"
        "2. Review the search result and candidate parts. Check whether each candidate is an exact match or only a possible alternative, and inspect the available manufacturer and supplier evidence.\n"
        "3. Verify the engineering requirements that matter for your design, including package, pinout, electrical limits, temperature range, lifecycle, and datasheet details. Use Compare Parts or Datasheet Q&A for closer review.\n"
        "4. Open the saved BOM report's Governance · Engineering decisions card to record the selected candidate, reviewer, and rationale.\n"
        "5. If approved, update your source BOM yourself and upload the change as a new revision in BOM Analyzer.\n\n"
        "A candidate is not an automatic interchangeability approval, and Cadivor does not silently edit the saved BOM."
    ),
    "compare": (
        "To compare component candidates:\n\n"
        "1. Open Compare Parts and enter the current component's exact part number and manufacturer.\n"
        "2. Add up to four candidate part numbers. Include the saved BOM context or datasheets when they are available.\n"
        "3. Run the comparison, then review the side-by-side attributes, supplier evidence, and fields that are missing or different.\n"
        "4. Check the attributes against your circuit and manufacturing requirements. A similar name, package, or score by itself does not prove that two parts are interchangeable.\n"
        "5. Record the engineering rationale in the saved report's Governance · Engineering decisions card if you want a traceable review, then update the source BOM and upload a new revision after approval."
    ),
    "decisions": (
        "To record an engineering decision:\n\n"
        "1. Open the relevant saved BOM report and select its Governance · Engineering decisions card. This keeps the decision tied to that BOM and its revision history.\n"
        "2. Select the affected part and enter the proposed choice, decision status, rationale, and reviewer or owner requested by the form.\n"
        "3. Review the linked BOM evidence and any comparison or supplier snapshots before submitting the record.\n"
        "4. The report card keeps the recorded outcome, comparison context, read-only sharing, and approver invitations together for that BOM.\n\n"
        "The record preserves the review trail; it does not approve a part for your organization or modify the source BOM. Upload a new BOM revision after making an approved change."
    ),
    "monitoring": (
        "To monitor a component:\n\n"
        "1. Open Monitoring and choose the saved BOM or component you want to watch.\n"
        "2. Opt in the specific parts and select the available checks and alert preferences for your workspace.\n"
        "3. Run a refresh when you need a current check. Opening the page alone does not refresh supplier evidence; scheduled checks depend on the monitoring configuration.\n"
        "4. Review each observation, source, and checked date, then open the related part or report to assess a change.\n"
        "5. Update the BOM or record a decision through the appropriate workflow if action is needed.\n\n"
        "Only opted-in parts are monitored, and alerts reflect the evidence Cadivor could verify for those parts."
    ),
    "procurement": (
        "To review sourcing options in Procurement Advisor:\n\n"
        "1. Choose the saved BOM revision you want to source.\n"
        "2. Resolve any part-identity or availability blockers first; supplier offers should be evaluated against the exact component, not a loose text match.\n"
        "3. Review confirmed supplier coverage, stock, lead time, minimum order quantities, and price breaks where those fields are available.\n"
        "4. Import a supplier CSV/XLSX or record a quote when you need to add sourcing evidence, then review its source and date.\n"
        "5. Compare viable options and send a candidate to Cost Optimization or the saved report's Governance · Engineering decisions card for follow-up.\n\n"
        "Availability and prices are saved evidence snapshots, not guaranteed live quotes or purchase orders."
    ),
    "datasheet": (
        "To ask about a datasheet:\n\n"
        "1. Open Datasheet Q&A and select or enter the exact manufacturer and part number.\n"
        "2. Upload the component's datasheet PDF and wait for it to be processed.\n"
        "3. Ask a focused question, such as a parameter limit, pin function, package detail, or operating condition.\n"
        "4. Review the answer with its supporting datasheet evidence. Check the cited material yourself, especially where a value is absent, ambiguous, or conditional.\n"
        "5. Compare the result with your circuit requirements and record any resulting decision in the saved report's Governance · Engineering decisions card.\n\n"
        "The answer is bounded by the document and evidence available in that Q&A; it is not an independent component qualification."
    ),
    "impact": (
        "To see where a component is used:\n\n"
        "1. Open Component Impact and search by the component's manufacturer part number; include the manufacturer if needed to distinguish similar part numbers.\n"
        "2. Review the saved BOMs and revisions that contain the component.\n"
        "3. Open each affected report to understand the component's role in that BOM and review its evidence and risk.\n"
        "4. Use the report's replacement, procurement, monitoring, or decision workflow to investigate follow-up.\n\n"
        "Component Impact searches designs saved in Cadivor. It cannot show an unsaved or unuploaded design."
    ),
    "cost": (
        "Cost Optimization estimates a BOM's priced cost and highlights possible savings from saved pricing. Use it like this:\n\n"
        "1. Start with a saved BOM analysis. If prices are missing, import a price sheet or record a supplier quote in Procurement Advisor.\n"
        "2. Set the build quantity and select Recalculate. Changing quantity alone does not fetch prices; it recalculates order quantities and applies any saved price tiers.\n"
        "3. Review the priced subtotal, price coverage, largest cost drivers, missing prices, and savings opportunities. Totals are partial when a BOM line has no applicable saved price.\n"
        "4. Check each opportunity's current and suggested supplier, price evidence, dates, and estimated net savings. For a price break, the estimate subtracts the cost of extra units needed to reach that break.\n"
        "5. Open Review quote and verify the part identity, supplier, price, availability, minimum order quantity, design fit, freight, and taxes before acting.\n"
        "6. You can record a pending sourcing decision with a reviewer and rationale. Cadivor does not edit the source BOM automatically; make the change in your BOM and upload the next revision if you approve it.\n\n"
        "Saved prices are point-in-time records, not guaranteed live quotes or guaranteed savings."
    ),
    "supply": (
        "Supply Risk Scenario stress-tests whether the inventory recorded for a BOM could cover a planned build under your assumptions:\n\n"
        "1. Open the saved BOM or portfolio scenario you want to assess. Use a single BOM when you need results tied to one revision.\n"
        "2. Set the planned build quantity and the inventory-reduction percentage. The reduction is a stress assumption for usable stock; it does not change the saved inventory record.\n"
        "3. Run the scenario, then compare the baseline build capacity with the scenario capacity. Review the limiting part and the parts that fall short, including the shortfall for each part.\n"
        "4. Check the inventory source and observation date before treating a result as actionable. Missing inventory is unknown, not proof of zero stock, and the scenario does not itself refresh supplier data.\n"
        "5. Refresh or add stock evidence in Procurement Advisor if needed. When the single-BOM save option is available, save the assumptions and results to the report for later review.\n\n"
        "The result is a planning scenario based on recorded inventory and the assumptions you entered; it is not a delivery or availability guarantee."
    ),
    "portfolio": (
        "To review portfolio-wide exposure:\n\n"
        "1. Open Portfolio Intelligence after you have saved BOM analyses.\n"
        "2. Review the portfolio health and risk signals across the latest saved revision of each BOM, along with evidence coverage and any withheld or unassessed areas.\n"
        "3. Inspect shared components to find parts that appear in more than one saved BOM, then open the affected reports for component-level evidence.\n"
        "4. Use Monitoring, Procurement Advisor, or the affected report's Governance · Engineering decisions card for follow-up on specific parts.\n\n"
        "Portfolio indicators summarize saved evidence. A missing or stale check is not the same as a verified low risk, and unsaved designs are not included."
    ),
    "api": (
        "To connect Cadivor through its API:\n\n"
        "1. Open APIs and review the authentication, endpoint, and integration documentation for the workflow you are building.\n"
        "2. Create a named workspace API key and copy the secret when it is shown; store it in a server-side secret manager or environment variable.\n"
        "3. Make a small authenticated request from your backend and confirm the response and permissions before wiring it into a larger workflow.\n"
        "4. Rotate keys by installing and verifying the new key before revoking the old one. Do not put secrets in browser code, a public repository, or screenshots.\n\n"
        "The guide can point you to setup information, but it cannot create or validate a key for you."
    ),
    "settings": (
        "To change Cadivor preferences:\n\n"
        "1. Open Settings and review your profile and workspace preference sections.\n"
        "2. Update the fields you need, such as language, time zone, appearance, density, units, or currency when those options are available.\n"
        "3. Save the changes and revisit the relevant workspace to confirm the display reflects your preferences.\n"
        "4. For plan, trial, or subscription changes, use the billing controls shown in Settings rather than changing a display preference."
    ),
}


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
    history_topic = _history_topic(history)
    topic_from_history = topic == "overview" and history_topic != "overview"
    if topic_from_history:
        topic = history_topic
    direct_navigation_requested = bool(_DIRECT_NAVIGATION_CUES.search(clean_question))
    detail_requested = bool(
        _DETAIL_REQUEST_CUES.search(clean_question)
        or _WORKFLOW_CUES.search(clean_question)
        or (topic_from_history and _FOLLOW_UP_CUES.search(clean_question))
        # A named workflow question should explain the workflow by default. Keep
        # direct "where do I go" questions concise and link-first.
        or (topic in _WORKFLOW_GUIDANCE and not direct_navigation_requested)
    )
    if topic == "overview" and detail_requested:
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
        decision_href = "/reports"
        if report_id:
            decision_href = f"/reports/{quote(report_id, safe='')}?panel=decisions"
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
            "Then record the rationale in the report’s Governance · Engineering decisions card. To apply the change, update your source BOM and upload it in BOM Analyzer as a new revision; Cadivor keeps the earlier revision for traceability. "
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
                "Open the Governance · Engineering decisions card on a saved BOM report to review its decision history, share a read-only record, and invite an approver. The panel stays scoped to that BOM and its revisions.",
                [_action("Open BOM decision records", f"/reports/{quote(report_id, safe='')}?panel=decisions" if report_id else "/reports")],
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
                "Which Cadivor workflow should I explain? I can walk through Supply Risk Scenario, Cost Optimization, Procurement Advisor, replacement review, Compare Parts, Monitoring, Datasheet Q&A, and the other workspaces.",
                [
                    _action("Supply Risk Scenario", "/supply-risk"),
                    _action("Cost Optimization", "/cost-optimization"),
                    _action("Procurement Advisor", "/procurement"),
                    _action("Find a replacement", "/find-replacement"),
                    _action("Compare Parts", "/compare-parts"),
                    _action("All Cadivor workspaces", "/ask-cadivor?mode=guide"),
                ],
            ),
            "overview": (
                "I can explain how to use Cadivor's workspaces, including what information to enter, how to read results, and what each workflow does not verify. Ask for steps for any workspace, or choose one from the links.",
                [
                    _action("BOM Analyzer", "/bom-analyzer"),
                    _action("Reports", "/reports"),
                    _action("Find a replacement", "/find-replacement"),
                    _action("Compare Parts", "/compare-parts"),
                    _action("BOM Governance", "/reports"),
                    _action("Monitoring", "/monitoring"),
                    _action("Procurement Advisor", "/procurement"),
                    _action("Datasheet Q&A", "/datasheet-qa"),
                    _action("Component Impact", "/design-impact"),
                    _action("Cost Optimization", "/cost-optimization"),
                    _action("Supply Risk Scenario", "/supply-risk"),
                    _action("Portfolio Intelligence", "/portfolio-intelligence"),
                    _action("APIs", "/apis"),
                    _action("Settings", "/settings"),
                ],
            ),
        }
        answer, actions = guide[topic]
        if report_id and topic in {"monitoring", "decisions", "reports"}:
            actions.insert(0, _action("Return to this saved BOM", f"/reports/{quote(report_id, safe='')}"))

    if detail_requested and topic in _WORKFLOW_GUIDANCE:
        answer = _WORKFLOW_GUIDANCE[topic]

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
