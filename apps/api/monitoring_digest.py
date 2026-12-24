"""Build a compact, email-client-safe weekly monitoring digest."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
import re
from typing import Any

from src.urls import app_url


def _key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _date(value: Any) -> float:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0


def _severity(value: Any) -> str:
    return {"critical": "High Risk", "high": "High Risk", "high risk": "High Risk",
            "medium": "Medium Risk", "medium risk": "Medium Risk", "low": "Low Risk",
            "low risk": "Low Risk"}.get(_key(value), "Needs Review")


_RANK = {"High Risk": 0, "Medium Risk": 1, "Low Risk": 2, "Needs Review": 3}


def _weeks(value: Any) -> str:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:w(?:ee)?ks?)?\s*", str(value or ""), re.I)
    if not match:
        return ""
    number = float(match.group(1))
    return f"{number:.1f}".removesuffix(".0")


def _signal(alert: dict[str, Any]) -> tuple[int, str, str]:
    """Return priority, badge and a bounded takeaway from known signal fields."""
    kind = _key(alert.get("alert_type"))
    message = _key(alert.get("alert_message") or alert.get("message"))
    current = _key(alert.get("current_value"))
    live = _key(alert.get("evidence_source")) == "live-authorized-supplier"
    if "lifecycle" in kind:
        if "conflict" in message or "conflict" in current:
            prefix = "Authorized supplier lifecycle records" if live else "Lifecycle records"
            return 0, "Lifecycle Conflict", f"{prefix} conflict — verify manufacturer status."
        status = next((label for term, label in (
            ("obsolete", "Obsolete"), ("not recommended", "NRND"), ("nrnd", "NRND"),
            ("last time buy", "Last Time Buy"), ("end of life", "End of Life"),
            ("eol", "End of Life"),
        ) if term in current or term in kind), "")
        if "last time buy" in kind or "end of life" in kind:
            label = "Last time buy" if "last time buy" in kind else "End of life"
            date = str(alert.get("current_value") or "").strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                return 0, status or "Lifecycle", f"{label} date recorded as {date}. Review the source."
        if status:
            evidence = "live authorized supplier evidence" if live else "the saved analysis"
            return 0, status, f"Lifecycle recorded as {status} in {evidence}."
        return 1, "Lifecycle", "Lifecycle status changed. Verify manufacturer status."
    if "lead time" in kind or "lead_time" in kind:
        weeks = _weeks(alert.get("current_value"))
        before = _weeks(alert.get("previous_value"))
        if weeks:
            increased = "increased" if before and float(weeks) > float(before) else "is recorded"
            exposure = " (single-source exposure)" if "single-source exposure" in message else ""
            return 1, "Lead Time", f"Lead time {increased} to {weeks} weeks{exposure}."
        return 1, "Lead Time", "Lead time changed. Review the latest supplier evidence."
    if "stock" in kind or "availability" in kind or "inventory" in kind:
        return 2, "Availability", "Available stock changed. Review current supply."
    if "price" in kind:
        return 2, "Price", "Unit price changed. Review the latest supplier pricing."
    if "pcn" in kind or "product change notice" in kind:
        return 1, "PCN", "A supplier product change notice needs review."
    if "blocker" in kind:
        return 1, "Blocker", "A new supply blocker needs review."
    if "risk" in kind:
        if "lifecycle records conflict" in message:
            prefix = "Authorized supplier lifecycle records" if live else "Lifecycle records"
            return 0, "Lifecycle Conflict", f"{prefix} conflict — verify manufacturer status."
        lead = re.search(r"verified manufacturer lead time is (?:at least )?(\d+) weeks", message)
        if lead:
            return 1, "Lead Time", f"Verified manufacturer lead time is {lead.group(1)} weeks or longer."
        if "only one checked supplier returned this exact part" in message:
            return 2, "Single Source", "Only one checked supplier returned this exact part."
        if "no on-hand stock" in message:
            return 2, "Availability", "No on-hand stock was reported by the checked suppliers."
        level = _severity(alert.get("severity"))
        if level in {"High Risk", "Medium Risk", "Low Risk"}:
            return 3, "Risk", f"Latest monitoring assessment indicates {level.lower()}."
        return 3, "Risk", "Supplier risk needs review."
    return 4, "Signal", "A supplier monitoring signal needs review."


def summarize_alerts(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine triggers for the same project and MPN, keeping the highest severity."""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for alert in alerts:
        mpn = str(alert.get("part_number") or alert.get("mpn") or "").strip()
        if not mpn:
            continue
        project = str(alert.get("project_name") or "Unassigned project").strip()
        key = (_key(project), _key(mpn))
        severity = _severity(alert.get("severity"))
        priority, badge, summary = _signal(alert)
        stamp = _date(alert.get("created_at"))
        if key not in grouped:
            grouped[key] = {
                "project_name": project, "mpn": mpn, "severity": severity,
                "manufacturer": str(alert.get("manufacturer") or "").strip(),
                "analysis_id": str(alert.get("analysis_id") or ""),
                "bom_name": str(alert.get("bom_name") or ""),
                "revision": str(alert.get("revision") or ""),
                "badges": [], "summary": summary, "_priority": (priority, -stamp),
                "_stamp": stamp, "_boms": set(),
            }
        row = grouped[key]
        if _RANK[severity] < _RANK[row["severity"]]:
            row["severity"] = severity
        if badge not in row["badges"] and badge != "Risk":
            row["badges"].append(badge)
        if (priority, -stamp) < row["_priority"]:
            row["summary"], row["_priority"] = summary, (priority, -stamp)
        row["_stamp"] = max(row["_stamp"], stamp)
        if not row["manufacturer"]:
            row["manufacturer"] = str(alert.get("manufacturer") or "").strip()
        row["_boms"].add((str(alert.get("bom_name") or ""), str(alert.get("revision") or "")))
    rows = sorted(grouped.values(), key=lambda r: (_RANK[r["severity"]], -r["_stamp"], _key(r["project_name"]), _key(r["mpn"])))
    for row in rows:
        row["multiple_boms"] = len(row.pop("_boms")) > 1
        row.pop("_priority")
        row.pop("_stamp")
    return rows


def _e(value: Any) -> str:
    return escape(str(value or ""), quote=True)


def _bom_label(row: dict[str, Any]) -> str:
    parts = [str(row.get("bom_name") or "").strip()]
    revision = str(row.get("revision") or "").strip()
    if revision:
        parts.append(revision if revision.lower().startswith("rev ") else f"Rev {revision}")
    return " · ".join(part for part in parts if part)


def render_digest(rows: list[dict[str, Any]], active_projects: int, *, now: datetime | None = None) -> tuple[str, str]:
    """Return HTML and a plain-text alternative. Rows should already be deduplicated."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    date = f"{now:%b} {now.day}, {now.year}"
    start = now - timedelta(days=7)
    date_range = f"{start:%b} {start.day} – {now:%b} {now.day}, {now.year}"
    high = sum(row["severity"] == "High Risk" for row in rows)
    medium = sum(row["severity"] == "Medium Risk" for row in rows)
    shown = rows[:8]
    monitoring_url = app_url("/monitoring")
    settings_url = app_url("/settings")
    footer = ("You are receiving this digest because scheduled monitoring is active on your "
              "Cadivor workspace. Manage alert preferences in Workspace Settings.")
    cta = f"Review All {len(rows)} Alerts in Cadivor →"
    font = "font-family:Arial,Helvetica,sans-serif;"
    table = 'role="presentation" cellpadding="0" cellspacing="0" border="0"'
    scorecards = ""
    for number, label, color in ((high, "High-Risk Signals", "#DC2626"),
                                 (medium, "Medium Signals", "#D97706"),
                                 (max(0, active_projects), "Active Projects", "#2563EB")):
        scorecards += (f'<td width="33%" valign="top" style="padding:12px 8px;border:1px solid #E2E8F0;'
                       f'background-color:#F8FAFC;{font}text-align:center;">'
                       f'<strong style="display:block;font-size:26px;line-height:32px;color:{color};">{number}</strong>'
                       f'<span style="font-size:12px;line-height:18px;color:#475569;">{label}</span></td>')
    # Group the highest-priority rows by project while preserving their first-seen order.
    projects: dict[str, list[dict[str, Any]]] = {}
    for row in shown:
        projects.setdefault(_key(row["project_name"]), []).append(row)
    sections = []
    lines = ["Cadivor Weekly Supply & Lifecycle Digest", date_range,
             f"{high} High-Risk Signals · {medium} Medium Signals · {max(0, active_projects)} Active Projects", ""]
    for project_rows in projects.values():
        project = project_rows[0]["project_name"]
        heading = f"Project: {project}"
        labels = {_bom_label(row) for row in project_rows if _bom_label(row)}
        if len(labels) == 1:
            heading += " · " + next(iter(labels))
        lines.append(heading)
        section = (f'<tr><td colspan="2" style="padding:16px 12px 8px;background-color:#F1F5F9;'
                   f'border-bottom:1px solid #E2E8F0;{font}font-size:13px;font-weight:700;color:#334155;">'
                   f'{_e(heading)}</td></tr>')
        for row in project_rows:
            severity = row["severity"]
            bg, color = {"High Risk": ("#FEF2F2", "#DC2626"), "Medium Risk": ("#FFFBEB", "#D97706")}.get(
                severity, ("#F1F5F9", "#475569"))
            url = app_url("/monitoring", mpn=row["mpn"], analysis_id=row.get("analysis_id"))
            badges = "".join(
                f' <span style="display:inline-block;padding:3px 7px;border:1px solid #E2E8F0;'
                f'border-radius:6px;font-size:11px;line-height:16px;color:#475569;background-color:#F8FAFC;">{_e(badge)}</span>'
                for badge in row["badges"]
            )
            manufacturer = row.get("manufacturer") or "Manufacturer not recorded"
            bom = _bom_label(row) if len(labels) > 1 else ""
            context = f' · {_e(bom)}' if bom else ""
            if row.get("multiple_boms"):
                context += " · Multiple BOMs"
            section += (f'<tr><td valign="top" style="padding:14px 4px 14px 12px;border-bottom:1px solid #E2E8F0;'
                        f'{font}overflow-wrap:anywhere;">'
                        f'<strong style="font-size:16px;line-height:22px;color:#0F172A;">{_e(row["mpn"])}</strong>'
                        f'<span style="font-size:12px;color:#64748B;"> · {_e(manufacturer)}{context}</span><br>'
                        f'<span style="display:inline-block;margin-top:5px;padding:3px 7px;border-radius:6px;'
                        f'font-size:11px;line-height:16px;font-weight:700;background-color:{bg};color:{color};">{_e(severity)}</span>'
                        f'{badges}<br><span style="font-size:14px;line-height:21px;color:#475569;">{_e(row["summary"])}</span></td>'
                        f'<td width="68" align="right" valign="middle" style="padding:12px 12px 12px 4px;'
                        f'border-bottom:1px solid #E2E8F0;{font}white-space:nowrap;">'
                        f'<a href="{_e(url)}" style="color:#2563EB;font-size:13px;font-weight:700;text-decoration:none;">Inspect →</a></td></tr>')
            labels_text = " · ".join([severity, *row["badges"]])
            lines.extend([f'{row["mpn"]} · {manufacturer} · {labels_text}', row["summary"], f"Inspect: {url}", ""])
        sections.append(section)
    if not shown:
        sections.append(f'<tr><td colspan="2" style="padding:20px 12px;{font}font-size:14px;color:#475569;">No new active monitoring alerts were recorded in the past seven days.</td></tr>')
        lines.append("No new active monitoring alerts were recorded in the past seven days.")
    omitted = len(rows) - len(shown)
    more = ""
    if omitted:
        more = f'<p style="{font}font-size:13px;line-height:19px;color:#64748B;">{omitted} more alerts are available in Monitoring.</p>'
        lines.append(f"{omitted} more alerts are available in Monitoring.")
    html = f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#F8FAFC;{font}">
<table {table} width="100%" bgcolor="#F8FAFC" style="width:100%;background-color:#F8FAFC;"><tr><td align="center" style="padding:20px 8px;">
<!--[if mso]><table role="presentation" width="640" align="center"><tr><td><![endif]-->
<table {table} width="100%" bgcolor="#FFFFFF" style="width:100%;max-width:640px;background-color:#FFFFFF;border:1px solid #E2E8F0;">
<tr><td style="padding:16px 20px;border-bottom:1px solid #E2E8F0;">
<table {table} width="100%"><tr><td valign="middle" style="{font}"><span style="display:inline-block;padding:6px 10px;border-radius:6px;background-color:#2563EB;color:#FFFFFF;font-size:16px;font-weight:700;">Cadivor</span></td>
<td align="right" valign="middle" style="{font}font-size:12px;line-height:18px;color:#64748B;">Weekly Digest · {_e(date)}</td></tr></table></td></tr>
<tr><td style="padding:22px 20px 12px;{font}"><h1 style="margin:0;font-size:24px;line-height:31px;color:#0F172A;">Weekly Supply &amp; Lifecycle Digest</h1>
<p style="margin:8px 0 0;font-size:15px;line-height:22px;color:#475569;">Summary of supplier changes across your monitored BOMs</p>
<p style="margin:4px 0 0;font-size:12px;line-height:18px;color:#64748B;">{_e(date_range)}</p></td></tr>
<tr><td style="padding:8px 20px 20px;"><table {table} width="100%" style="width:100%;border-collapse:collapse;"><tr>{scorecards}</tr></table></td></tr>
<tr><td style="padding:0 12px 12px;"><table {table} width="100%" style="width:100%;border-collapse:collapse;">{''.join(sections)}</table>{more}</td></tr>
<tr><td align="center" style="padding:12px 20px 24px;"><table {table}><tr><td align="center" bgcolor="#2563EB" style="background-color:#2563EB;border-radius:8px;">
<a href="{_e(monitoring_url)}" style="display:inline-block;padding:12px 24px;{font}font-size:15px;font-weight:600;line-height:20px;color:#FFFFFF;text-decoration:none;">{_e(cta)}</a></td></tr></table></td></tr>
<tr><td style="padding:16px 20px;border-top:1px solid #E2E8F0;{font}font-size:12px;line-height:18px;color:#64748B;">
You are receiving this digest because scheduled monitoring is active on your Cadivor workspace. Manage alert preferences in <a href="{_e(settings_url)}" style="color:#64748B;text-decoration:underline;">Workspace Settings</a>.</td></tr>
</table><!--[if mso]></td></tr></table><![endif]--></td></tr></table></body></html>'''
    lines.extend(["", f"{cta}: {monitoring_url}", "", footer, settings_url])
    return html, "\n".join(lines)
