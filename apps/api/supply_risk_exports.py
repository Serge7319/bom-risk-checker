"""Excel and PDF exports for saved-evidence supply readiness scenarios."""
from __future__ import annotations

from io import BytesIO
import re
from typing import Any
from xml.sax.saxutils import escape


_NOTICE = (
    "This what-if plan uses the selected BOM's saved stock, supplier, and lead-time evidence. "
    "It is a planning scenario, not a live inventory check, purchase commitment, or engineering qualification. "
    "Unknown stock remains unknown. Confirm current availability and terms with the supplier before release."
)


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        value = "; ".join(map(str, value)) if not isinstance(value, dict) else str(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _filename(value: Any, extension: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "saved-bom"))
    stem = re.sub(r"[-_.]{2,}", "-", stem).strip("-_.")[:80] or "saved-bom"
    return f"cadivor-build-readiness-{stem}.{extension}"


def _pdf_text(value: Any) -> str:
    return str(value or "").replace("→", "to").replace("·", " | ").encode("ascii", "replace").decode("ascii")


def build_supply_risk_export(
    export_format: str,
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    selected_mitigations: list[dict[str, Any]],
) -> tuple[bytes, str, str]:
    normalized_format = str(export_format or "").strip().lower()
    if normalized_format not in {"xlsx", "pdf"}:
        raise ValueError("Choose xlsx or pdf.")
    title = str(context.get("bom_name") or context.get("filename") or context.get("analysis_label") or "Saved BOM")
    columns = [
        "Part Number", "Manufacturer", "Quantity per Build", "Target Build Quantity",
        "Required Units", "Scenario Stock", "Effective Stock After Mitigation", "Shortage Units", "Scenario Buildable Units",
        "Lead Time Weeks", "Scenario Status", "Supplier Sources", "Mitigation Type",
        "Recommended MPN", "Recommended Supplier", "Mitigation Stock",
        "Mitigation Lead Time Weeks", "Mitigation Unit Price", "Mitigation Currency",
        "Mitigation Evidence Retrieved At", "Lifecycle", "Scenario Risk",
    ]

    def key(row: dict[str, Any]) -> tuple[str, str]:
        return (
            str(row.get("Part Number") or "").strip().casefold(),
            str(row.get("Manufacturer") or "").strip().casefold(),
        )

    selected_by_part = {
        (str(row.get("mpn") or "").strip().casefold(), str(row.get("manufacturer") or "").strip().casefold()): row
        for row in selected_mitigations
    }
    build_quantity = int(context.get("build_quantity") or 0)
    records = []
    for row in rows:
        selected = selected_by_part.get(key(row)) or {}
        try:
            base_stock = float(row.get("Scenario Stock")) if row.get("Scenario Stock") is not None else None
        except (TypeError, ValueError, OverflowError):
            base_stock = None
        try:
            mitigation_stock = float(selected.get("available_stock")) if selected.get("available_stock") is not None else None
        except (TypeError, ValueError, OverflowError):
            mitigation_stock = None
        effective_stock = base_stock
        if selected and mitigation_stock is not None:
            if selected.get("mitigation_type") == "approved-alternate":
                effective_stock = (base_stock or 0) + mitigation_stock
            else:
                effective_stock = max(base_stock or 0, mitigation_stock)
        try:
            quantity_per_build = float(row.get("Quantity per Build") or 0)
        except (TypeError, ValueError, OverflowError):
            quantity_per_build = 0
        try:
            required_units = float(row.get("Required Units")) if row.get("Required Units") is not None else None
        except (TypeError, ValueError, OverflowError):
            required_units = None
        buildable_units = int(effective_stock // quantity_per_build) if effective_stock is not None and quantity_per_build > 0 else None
        shortage_units = max(0, int(required_units - effective_stock)) if required_units is not None and effective_stock is not None else None
        scenario_status = (
            "Unknown" if effective_stock is None or required_units is None
            else "Covered" if effective_stock >= required_units
            else "Short"
        )
        records.append({
            "Part Number": _cell(row.get("Part Number")),
            "Manufacturer": _cell(row.get("Manufacturer")),
            "Quantity per Build": row.get("Quantity per Build"),
            "Target Build Quantity": build_quantity,
            "Required Units": row.get("Required Units"),
            "Scenario Stock": row.get("Scenario Stock"),
            "Effective Stock After Mitigation": effective_stock,
            "Shortage Units": shortage_units,
            "Scenario Buildable Units": buildable_units,
            "Lead Time Weeks": row.get("Lead Time Weeks"),
            "Scenario Status": scenario_status,
            "Supplier Sources": row.get("Scenario Sources") if row.get("Scenario Sources") is not None else row.get("Original Sources"),
            "Mitigation Type": _cell(selected.get("mitigation_type")),
            "Recommended MPN": _cell(selected.get("recommended_mpn")),
            "Recommended Supplier": _cell(selected.get("supplier")),
            "Mitigation Stock": selected.get("available_stock"),
            "Mitigation Lead Time Weeks": selected.get("lead_time_weeks"),
            "Mitigation Unit Price": selected.get("unit_price"),
            "Mitigation Currency": _cell(selected.get("currency")),
            "Mitigation Evidence Retrieved At": _cell(selected.get("retrieved_at")),
            "Lifecycle": _cell(row.get("Lifecycle")),
            "Scenario Risk": row.get("Scenario Risk"),
        })

    scenario_label = str(context.get("stress_test") or "baseline").replace("-", " ").title()
    horizon = str(context.get("lead_time_horizon") or "not specified").replace("-", " ")
    notice = f"Scenario: {scenario_label} | Lead-time horizon: {horizon} | Supported builds from known stock: {context.get('known_buildable_units', 'unknown')} | Stock coverage: {context.get('stock_coverage', 'unknown')}"

    if normalized_format == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Build Readiness"
        sheet.append(["Cadivor What-If Build Readiness Plan"])
        sheet.append(["BOM", _cell(title)])
        sheet.append(["Scenario", _cell(notice)])
        sheet.append(["Evidence note", _cell(_NOTICE)])
        sheet.append([])
        sheet.append(columns)
        header_row = sheet.max_row
        for record in records:
            sheet.append([record.get(column, "") for column in columns])
        for cell in sheet[header_row]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1D4ED8")
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        sheet.freeze_panes = f"A{header_row + 1}"
        sheet.auto_filter.ref = f"A{header_row}:{get_column_letter(len(columns))}{sheet.max_row}"
        for column_index, column in enumerate(columns, start=1):
            values = [str(column)] + [str(record.get(column) or "") for record in records]
            width = min(42, max(13, max((len(value) for value in values), default=12) + 2))
            sheet.column_dimensions[get_column_letter(column_index)].width = width
        for row_cells in sheet.iter_rows(min_row=header_row + 1):
            for cell in row_cells:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        output = BytesIO()
        workbook.save(output)
        return output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", _filename(title, "xlsx")

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=landscape(letter), leftMargin=.35 * inch, rightMargin=.35 * inch, topMargin=.4 * inch, bottomMargin=.4 * inch)
    styles = getSampleStyleSheet()
    body = ParagraphStyle("supplyBody", parent=styles["BodyText"], fontSize=6.4, leading=7.8, alignment=TA_LEFT)
    story = [
        Paragraph("Cadivor What-If Build Readiness Plan", styles["Title"]),
        Paragraph(escape(_pdf_text(f"BOM: {title} | {notice}")), styles["BodyText"]),
        Spacer(1, 6),
        Paragraph(escape(_pdf_text(_NOTICE)), body),
        Spacer(1, 8),
    ]
    pdf_columns = ["Part / manufacturer", "Need / available", "Shortfall", "Capacity", "Lead", "Scenario", "Selected mitigation", "Stock / price", "Evidence date"]
    table_rows = [[Paragraph(f"<b>{name}</b>", body) for name in pdf_columns]]
    for row, record in zip(rows, records):
        values = [
            f"{record['Part Number']} / {record['Manufacturer']}",
            f"{record['Required Units']} / {record['Effective Stock After Mitigation'] if record['Effective Stock After Mitigation'] != '' else 'Unknown'}",
            str(record["Shortage Units"] if record["Shortage Units"] != "" else "Unknown"),
            str(record["Scenario Buildable Units"] if record["Scenario Buildable Units"] != "" else "Unknown"),
            f"{record['Lead Time Weeks']} w" if record["Lead Time Weeks"] != "" else "Unknown",
            str(record["Scenario Status"]),
            f"{record['Recommended MPN'] or record['Mitigation Type']} / {record['Recommended Supplier']}",
            f"{record['Mitigation Stock'] or ''} / {record['Mitigation Currency']} {record['Mitigation Unit Price'] or ''}",
            str(record["Mitigation Evidence Retrieved At"] or "Not recorded"),
        ]
        table_rows.append([Paragraph(escape(_pdf_text(value)), body) for value in values])
    table = Table(table_rows, repeatRows=1, colWidths=[1.5 * inch, .95 * inch, .55 * inch, .55 * inch, .5 * inch, .65 * inch, 1.4 * inch, .9 * inch, .9 * inch])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1D4ED8")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
    ]))
    story.append(table)
    document.build(story)
    return output.getvalue(), "application/pdf", _filename(title, "pdf")
