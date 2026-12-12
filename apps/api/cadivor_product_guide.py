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
_PRODUCT_EXPLANATION_CUES = re.compile(
    r"\b(?:how\s+(?:does|do|can)\s+.+?\s+work|what\s+is\s+(?:the\s+)?(?:workflow|process|purpose)\s+for|"
    r"explain\s+(?:the\s+)?(?:workflow|process|how)|walk\s+me\s+through)\b",
    re.IGNORECASE,
)
_FOLLOW_UP_CUES = re.compile(
    r"\b(?:those\s+steps|that\s+process|that\s+workflow|this\s+process|this\s+workflow|"
    r"step\s+by\s+step|explain\s+more|go\s+into\s+more\s+detail|how\s+does\s+that\s+work|"
    r"how\s+do\s+i\s+do\s+this|where\s+do\s+i\s+start\s+with\s+this|what\s+do\s+i\s+do\s+next)\b",
    re.IGNORECASE,
)
_GENERAL_HELP_CUES = re.compile(
    r"\b(?:what\s+(?:kind\s+of\s+)?questions?\s+(?:can|should)\s+i\s+ask|"
    r"what\s+can\s+you\s+help\s+(?:me\s+)?with|how\s+can\s+you\s+help|what\s+can\s+cadivor\s+do)\b",
    re.IGNORECASE,
)


def is_navigation_question(
    question: str,
    history: list[dict[str, str]] | None = None,
) -> bool:
    """Return true for explicit product-navigation or workflow questions."""
    clean_question = str(question or "").strip()
    if _DIRECT_NAVIGATION_CUES.search(clean_question) or _GENERAL_HELP_CUES.search(clean_question):
        return True
    topic = _choose_topic(clean_question)
    if topic == "overview" and _FOLLOW_UP_CUES.search(clean_question):
        topic = _history_topic(history)
    if _PRODUCT_EXPLANATION_CUES.search(clean_question) or re.search(r"\bexplain\b", clean_question, re.IGNORECASE):
        if topic == "bom":
            return bool(re.search(r"\b(bom analyzer|upload|revision|analysis workflow)\b", clean_question, re.IGNORECASE))
        return topic != "overview"
    if not _WORKFLOW_CUES.search(clean_question):
        return False
    if topic == "overview":
        return False
    if topic == "bom":
        return bool(re.search(r"\b(upload|revision|new analysis|create a bom|bom analyzer)\b", clean_question, re.IGNORECASE))
    return True


def _history_topic(history: list[dict[str, str]] | None) -> str:
    if not history:
        return "overview"
    # Use the latest user message that names a product area. Scanning all prior
    # assistant text can accidentally switch a Cost Optimization follow-up to
    # Monitoring just because that older answer mentioned monitoring first.
    for item in reversed(history[-12:]):
        if not isinstance(item, dict) or str(item.get("role") or "").lower() != "user":
            continue
        topic = _choose_topic(str(item.get("content") or ""))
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
    if re.search(r"\b(dashboard|home page|workspace home|home dashboard)\b", value):
        return "home"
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
    if re.search(r"\b(cost optimization|cost savings|cost plan|target cost)\b", value):
        return "cost"
    if re.search(
        r"\b(procurement|sourcing|distributor|supplier stock|supplier availability|quantity break|unit price|price coverage|price data|quotes?)\w*\b",
        value,
    ):
        return "procurement"
    if re.search(r"\b(portfolio|across (?:my|the) boms|multiple boms)\b", value):
        return "portfolio"
    if re.search(r"\b(component impact|where.?used|design impact)\w*\b", value):
        return "impact"
    if re.search(r"\b(plan|billing|subscription|account settings|workspace settings)\w*\b", value):
        return "settings"
    if re.search(r"\b(supply risk|scenario|lead time scenario)\w*\b", value):
        return "supply"
    if re.search(r"\b(cost|pricing|save money)\w*\b", value):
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


def _workspace_href(path: str, report_id: str = "", **query: str) -> str:
    params = {key: value for key, value in query.items() if value}
    if report_id:
        params.setdefault("analysis_id", report_id)
    return path + ("?" + urlencode(params) if params else "")


def build_product_guide_answer(
    *,
    question: str,
    history: list[dict[str, str]] | None = None,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a concise product answer with direct workspace links."""
    clean_question = str(question or "").strip()
    topic = _choose_topic(clean_question)
    if topic == "overview" and not _GENERAL_HELP_CUES.search(clean_question) and (
        _FOLLOW_UP_CUES.search(clean_question) or _DIRECT_NAVIGATION_CUES.search(clean_question)
    ):
        topic = _history_topic(history)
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
        replacement_href = _workspace_href(
            "/find-replacement",
            report_id,
            mpn=replacement_query.get("mpn", ""),
            manufacturer=replacement_query.get("manufacturer", ""),
        )
        if report_id:
            actions.append(_action("Open the saved BOM report", f"/reports/{quote(report_id, safe='')}"))
        decision_href = _workspace_href("/engineering-decisions", report_id)
        actions.extend(
            [
                _action("Find a replacement", replacement_href),
                _action("Compare candidate parts", _workspace_href("/compare-parts", report_id)),
                _action("Check a datasheet", _workspace_href("/datasheet-qa", report_id, mpn=replacement_query.get("mpn", ""), manufacturer=replacement_query.get("manufacturer", ""))),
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
            f"## Review a replacement for {part_name}\n"
            "1. Open **Find a replacement** from the flagged BOM row so the search starts with the exact part and saved analysis.\n"
            "2. Compare each candidate's manufacturer identity, package, electrical limits, lifecycle, available supplier evidence, and datasheet. Use **Compare Parts** or **Datasheet Q&A** when you need a closer check. A similar name or package alone does not prove interchangeability.\n"
            "3. Record the selected option, rationale, and review state in **Engineering Decisions**. Keep unresolved compatibility questions on hold for an engineer.\n"
            "4. To apply an approved change, update the source BOM and upload it in **BOM Analyzer** as a new revision. The existing saved revision remains available for traceability.\n\n"
            "Cadivor helps gather and organize evidence; it does not approve a substitute or insert it into the saved BOM automatically."
        )
    else:
        guide = {
            "monitoring": (
                "## Set up monitoring\n"
                "1. Open **Monitoring** and choose the saved BOM analysis you want to follow. Add the components whose supplier, availability, or lifecycle changes matter to your team.\n"
                "2. Opt the workspace and selected parts into scheduled checks. Where the scheduler is enabled, checks run on its configured cadence (currently every six hours). They use the saved analysis as the baseline; opening the page does not itself refresh supplier data.\n"
                "3. Open **Monitoring settings** to choose email alerts or a weekly digest. Slack delivery requires a configured incoming webhook.\n"
                "4. Review each alert against its source evidence, then record any engineering or sourcing action separately. Monitoring does not change a BOM or approve a part.\n\n"
                "If you came from a saved report, keep that same revision selected so the monitored parts and baseline stay aligned.",
                [_action("Open Monitoring", _workspace_href("/monitoring", report_id))],
            ),
            "home": (
                "## Use the Cadivor dashboard\n"
                "1. Open **Home** for a workspace-level view of saved BOMs, tracked components, review alerts, and lifecycle flags.\n"
                "2. Use **Needs attention** to open a finding in its saved BOM context; use **Recent BOM reviews** to return to a report.\n"
                "3. Use **Monitoring** to configure scheduled checks, or **BOM Analyzer** to start a new analysis. Dashboard counts summarize saved workspace data and do not refresh supplier evidence by themselves.",
                [_action("Open Home dashboard", "/")],
            ),
            "decisions": (
                "## Record an engineering decision\n"
                "1. Start from the relevant finding in its saved BOM report so you can confirm the exact MPN and evidence.\n"
                "2. Open **Engineering Decisions**, select the component and decision type, and state the action being taken (for example, approve a verified alternate, accept a documented risk, or hold for redesign).\n"
                "3. Add the rationale and owner or reviewer, then save the record. Keep the decision tied to the BOM revision and its evidence so later reviewers can see why it was made.\n"
                "4. If the BOM itself needs to change, upload the edited source file as a new revision in **BOM Analyzer**; the decision record does not silently rewrite the BOM.\n\n"
                "A decision record documents a review. It is not a substitute for electrical, safety, or release approval required by your process.",
                [_action("Open Engineering Decisions", _workspace_href("/engineering-decisions", report_id))],
            ),
            "datasheet": (
                "## Ask a datasheet question\n"
                "1. Open **Datasheet Q&A** and enter the exact manufacturer part number; add the manufacturer when known.\n"
                "2. Upload the PDF you want checked, then ask one focused question such as the recommended supply range or package dimensions.\n"
                "3. Review the answer and cited PDF evidence. If the document does not establish the exact part identity or does not contain the requested detail, treat the result as unverified and check the manufacturer's document.\n\n"
                "This workspace answers from the uploaded PDF; it does not fetch or certify a datasheet on its own.",
                [_action("Open Datasheet Q&A", _workspace_href("/datasheet-qa", report_id))],
            ),
            "compare": (
                "## Compare component candidates\n"
                "1. Open **Compare Parts** and enter the exact MPNs you want to evaluate.\n"
                "2. Review the fields available for both parts, including manufacturer identity, package, electrical attributes, lifecycle, and linked source evidence. Missing fields mean the comparison is incomplete.\n"
                "3. Check the datasheets and the design's operating limits before treating a candidate as compatible. Similarity or a matching package is not proof of drop-in compatibility.\n"
                "4. Record an approved choice and rationale in **Engineering Decisions**; update the BOM only in a new revision.",
                [_action("Open Compare Parts", _workspace_href("/compare-parts", report_id)), _action("Open Datasheet Q&A", _workspace_href("/datasheet-qa", report_id))],
            ),
            "procurement": (
                "## Review sourcing evidence\n"
                "1. Open **Procurement Advisor** for the saved BOM and select a component. Confirm the exact MPN and manufacturer before comparing offers.\n"
                "2. Review each available distributor's stock, lead time, quantity breaks, price, and retrieval time. A missing offer is not proof that a part is unavailable, and stock or pricing can change after retrieval.\n"
                "3. Add or import a quote when the source data is missing or you have a current supplier quote. Check currency, order quantity, and evidence date.\n"
                "4. Use verified saved prices in **Cost Optimization** to model a build quantity and compare opportunities. Validate quote terms before placing an order.",
                [_action("Open Procurement Advisor", _workspace_href("/procurement", report_id)), _action("Open Cost Optimization", _workspace_href("/cost-optimization", report_id))],
            ),
            "portfolio": (
                "## Review portfolio exposure\n"
                "1. Open **Portfolio Intelligence** to see the latest saved BOMs grouped across your workspace.\n"
                "2. Review which projects share components, where high-risk or unverified findings recur, and which saved analyses have health scores available. Unscored analyses remain unscored; the portfolio view does not infer missing evidence.\n"
                "3. Open the affected BOM report to inspect source evidence, then assign follow-up through Engineering Decisions or Monitoring.",
                [_action("Open Portfolio Intelligence", "/portfolio-intelligence")],
            ),
            "impact": (
                "## Find designs that use a component\n"
                "1. Open **Component Impact** and search by the component's exact MPN.\n"
                "2. Review the saved BOMs and project references returned for that part. The result covers saved analyses available to this workspace; it cannot identify designs that were never uploaded.\n"
                "3. Open an affected report to check the revision and evidence, then create a decision or a new BOM revision if follow-up is needed.",
                [_action("Open Component Impact", "/design-impact")],
            ),
            "cost": (
                "## How Cost Optimization works\n"
                "Cost Optimization models a selected saved BOM using prices already recorded for its component lines. It does not fetch new prices just because you change the build quantity.\n"
                "1. **Select a saved BOM.** Open Cost Optimization and choose the analysis you want to model. If the BOM is not saved yet, upload and analyze it in BOM Analyzer first.\n"
                "2. **Check price coverage.** The page uses supplier price snapshots saved with the analysis and quotes you record or import in Procurement Advisor. If lines have no applicable prices, add or import quotes there. To request a new supplier snapshot, reanalyze the saved BOM from BOM Analyzer; Cadivor preloads its parts and creates a new report while preserving the current one.\n"
                "3. **Set the scenario.** Enter the planned build quantity and, optionally, a target cost per unit. Select **Recalculate** to apply the saved unit prices and quantity breaks.\n"
                "4. **Review the result.** Check price coverage, per-build and run subtotals, largest cost drivers, and savings opportunities. Incomplete coverage produces partial totals; mixed currencies cannot be compared as one total.\n"
                "5. **Validate before acting.** Open the underlying price evidence and confirm quantity, currency, supplier, and quote terms. Record a sourcing decision from an opportunity when appropriate; suggested savings are not guaranteed quotes.\n\n"
                "Price data is a point-in-time record, not a live quote or purchasing commitment.",
                [
                    _action("Open Cost Optimization", _workspace_href("/cost-optimization", report_id)),
                    _action("Review prices in Procurement Advisor", _workspace_href("/procurement", report_id)),
                    *(
                        [_action("Reanalyze this BOM", _workspace_href("/bom-analyzer", source_analysis_id=report_id))]
                        if report_id
                        else []
                    ),
                ],
            ),
            "supply": (
                "## Model a supply risk scenario\n"
                "1. Open **Supply Risk Scenario** and select a saved BOM, or choose portfolio scope when you want to evaluate several saved BOMs together.\n"
                "2. Set the build quantity and scenario assumptions such as a stock reduction, then run the scenario.\n"
                "3. Review which parts become constrained and how the scenario affects coverage. Treat the output as a modeled scenario based on recorded inputs, not a supplier forecast.\n"
                "4. Save the scenario if you need to compare it later, and use Procurement Advisor or Engineering Decisions to assign follow-up.",
                [_action("Open Supply Risk Scenario", "/supply-risk")],
            ),
            "api": (
                "## Connect through the Cadivor API\n"
                "1. Open **APIs** to review the available integration guidance and workspace API key controls.\n"
                "2. Create a key only if you have permission, copy it when shown, and store it in your integration's secret store. Do not put keys in source control or share them in chat.\n"
                "3. Configure your application using the API documentation and test it in your own development workflow. Rotate a key by installing a replacement first, confirming it works, and then revoking the old key.\n\n"
                "The API page manages credentials; it does not configure an external integration for you.",
                [_action("Open APIs", "/apis")],
            ),
            "reports": (
                "## Open or export a BOM report\n"
                "1. Open **Reports** and select the saved BOM revision you need. Use the revision and project labels to confirm you have the right analysis.\n"
                "2. Open **View report** to inspect the health summary, component findings, and evidence. A missing or unverified source should stay labeled that way.\n"
                "3. Choose **Generate Report** to select a stakeholder template, scope, risk filters, and output format. Review the title and settings before generating PDF, Excel, or CSV.\n"
                "4. Share the export with its analysis date and source limits in mind; supplier snapshots are point-in-time evidence.",
                [_action("Open Reports", "/reports")],
            ),
            "bom": (
                "## Start a BOM analysis\n"
                "1. Open **BOM Analyzer** and enter a project name, BOM name, and revision if needed.\n"
                "2. Upload a CSV or XLSX file (or load the sample BOM). Review the detected columns and fix validation issues before analysis; part number and quantity are required.\n"
                "3. Run the analysis and review the returned component evidence, risk labels, and any rows marked as needing verification. Missing supplier evidence should not be treated as a confirmed risk or a confirmed safe part.\n"
                "4. Save the analysis to create a report you can reopen, ask about, monitor, or use in later revisions. Changes to an existing BOM are tracked by uploading a new revision.",
                [_action("Open BOM Analyzer", "/bom-analyzer")],
            ),
            "settings": (
                "## Manage workspace settings\n"
                "1. Open **Settings** and review the account and workspace sections available to your role.\n"
                "2. Update the relevant preference, save it, and confirm the change is reflected after navigation or refresh. Some admin controls are limited to workspace owners or administrators.\n"
                "3. For plan, billing, or credit questions, use the billing controls available from your account rather than sharing payment details in chat.",
                [_action("Open Settings", "/settings")],
            ),
            "overview": (
                "## What I can help with\n"
                "Use **Cadivor product guide** for navigation and workflow questions. For example, ask:\n"
                "- How do I set up Cost Optimization step by step?\n"
                "- How do I compare a replacement and record the decision?\n"
                "- How do I export an Engineering report?\n"
                "- Where can I configure monitoring alerts?\n\n"
                "Use **Saved BOM Q&A** with a report selected when you want findings grounded in that BOM's saved evidence, such as its highest-risk components or supplier evidence gaps. Product guidance does not refresh supplier data or consume Ask Cadivor credits.",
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
        if report_id and topic in {"monitoring", "decisions", "reports", "cost", "procurement", "compare", "datasheet"}:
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
