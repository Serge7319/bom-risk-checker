"""Excel and PDF exports for selected cost optimization scenarios."""
from __future__ import annotations

from io import BytesIO
import re
from typing import Any
from xml.sax.saxutils import escape


_NOTICE = (
    "Estimates use saved supplier snapshots and user-entered scenario quantities. "
    "They are not live quotes or purchase commitments. Freight, tax, reel-break, "
    "and requalification costs are included only when entered in the adjustment column."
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
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "cost-plan"))
    stem = re.sub(r"[-_.]{2,}", "-", stem).strip("-_.")[:80] or "cost-plan"
    return f"cadivor-cost-reduction-plan-{stem}.{extension}"


def _pdf_text(value: Any) -> str:
    return str(value or "").replace("→", "to").replace("·", " | ").encode("ascii", "replace").decode("ascii")


def build_cost_optimization_export(
    export_format: str,
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    adjustments: dict[str, float],
) -> tuple[bytes, str, str]:
    normalized_format = str(export_format or "").strip().lower()
    if normalized_format not in {"xlsx", "pdf"}:
        raise ValueError("Choose xlsx or pdf.")

    title = str(context.get("bom_name") or context.get("filename") or context.get("project_name") or "Saved BOM")
    build_quantity = int(context.get("build_quantity") or 0)
    columns = [
        "Part Number", "Manufacturer", "Lever", "Recommended Part Number",
        "Current Supplier", "Recommended Supplier", "Required Order Quantity",
        "Recommended Purchase Quantity", "Extra Quantity",
        "Current MOQ", "Current Pack Quantity", "Recommended MOQ", "Recommended Pack Quantity",
        "Current Packaging", "Recommended Packaging", "Current Build Cost",
        "Optimized Build Cost", "Estimated Run Savings", "Adjustment Costs",
        "Net Savings After Adjustments", "Currency", "Lifecycle Guardrail",
        "Compliance Guardrail", "Stock Guardrail", "Supplier Coverage Guardrail",
        "Lead Time Guardrail", "Portfolio BOM Count",
        "Portfolio Pool Units", "Portfolio Total Savings", "Current Price Evidence", "Target Price Evidence",
        "Current Price Retrieved At", "Target Price Retrieved At", "Price Source URL",
        "EDR Decision ID", "Reason",
    ]
    records = []
    for row in rows:
        opportunity_id = str(row.get("Opportunity ID") or "")
        adjustment = max(0.0, float(adjustments.get(opportunity_id) or 0.0))
        record = {
            "Part Number": row.get("Part Number"),
            "Manufacturer": row.get("Manufacturer"),
            "Lever": row.get("Lever") or row.get("Category"),
            "Recommended Part Number": row.get("Recommended Part Number"),
            "Current Supplier": row.get("Current Supplier"),
            "Recommended Supplier": row.get("Supplier"),
            "Required Order Quantity": row.get("Required Order Quantity"),
            "Recommended Purchase Quantity": row.get("Recommended Purchase Quantity") or row.get("Required Order Quantity"),
            "Extra Quantity": row.get("Extra Quantity"),
            "Current MOQ": row.get("Current Minimum Order Quantity"),
            "Current Pack Quantity": row.get("Current Pack Quantity"),
            "Recommended MOQ": row.get("Target Minimum Order Quantity"),
            "Recommended Pack Quantity": row.get("Target Pack Quantity"),
            "Current Packaging": row.get("Current Packaging"),
            "Recommended Packaging": row.get("Target Packaging"),
            "Current Build Cost": row.get("Current Build Cost"),
            "Optimized Build Cost": row.get("Optimized Build Cost"),
            "Estimated Run Savings": row.get("Estimated Run Savings"),
            "Adjustment Costs": adjustment,
            "Net Savings After Adjustments": float(row.get("Estimated Run Savings") or 0.0) - adjustment,
            "Currency": row.get("Currency"),
            "Lifecycle Guardrail": row.get("Lifecycle Guardrail"),
            "Compliance Guardrail": row.get("Compliance Guardrail"),
            "Stock Guardrail": row.get("Stock Guardrail"),
            "Supplier Coverage Guardrail": row.get("Supplier Coverage Guardrail"),
            "Lead Time Guardrail": row.get("Lead Time Guardrail"),
            "Portfolio BOM Count": row.get("Portfolio BOM Count"),
            "Portfolio Pool Units": row.get("Portfolio Pool Units"),
            "Portfolio Total Savings": row.get("Portfolio Total Savings"),
            "Current Price Evidence": row.get("Current Price Evidence"),
            "Target Price Evidence": row.get("Target Price Evidence"),
            "Current Price Retrieved At": row.get("Current Price Retrieved At"),
            "Target Price Retrieved At": row.get("Target Price Retrieved At"),
            "Price Source URL": row.get("Price Source URL"),
            "EDR Decision ID": row.get("EDR Decision ID"),
            "Reason": row.get("Reason"),
        }
        records.append({key: _cell(value) for key, value in record.items()})

    if normalized_format == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Cost Reduction Plan"
        sheet.append(["Cadivor Cost Reduction Plan"])
        sheet.append(["BOM", _cell(title)])
        sheet.append(["Build quantity scenario", build_quantity])
        sheet.append(["Evidence and cost note", _cell(_NOTICE)])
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
            width = min(48, max(13, max((len(value) for value in values), default=12) + 2))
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
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(letter),
        leftMargin=0.35 * inch,
        rightMargin=0.35 * inch,
        topMargin=0.4 * inch,
        bottomMargin=0.4 * inch,
    )
    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    body_style = ParagraphStyle("costBody", parent=styles["BodyText"], fontSize=6.5, leading=8, alignment=TA_LEFT)
    story = [
        Paragraph("Cadivor Cost Reduction Plan", title_style),
        Paragraph(escape(_pdf_text(f"BOM: {_cell(title)} | Build quantity scenario: {build_quantity:,}")), styles["BodyText"]),
        Spacer(1, 6),
        Paragraph(escape(_pdf_text(_NOTICE)), body_style),
        Spacer(1, 8),
    ]
    pdf_columns = [
        "Part Number", "Lever", "Recommended Part Number", "Current → recommended supplier",
        "Req. / buy qty", "Current / optimized cost", "Net savings", "Guardrails", "Evidence / reason",
    ]
    table_rows = [[Paragraph(f"<b>{name}</b>", body_style) for name in pdf_columns]]
    for source, record in zip(rows, records):
        required_qty = int(source.get("Required Order Quantity") or 0)
        purchase_qty = int(source.get("Recommended Purchase Quantity") or required_qty)
        quantity_terms = [
            f"{required_qty:,} req / {purchase_qty:,} buy",
            f"+{max(0, purchase_qty - required_qty):,} spare",
        ]
        if source.get("Target Minimum Order Quantity"):
            quantity_terms.append(f"MOQ {int(float(source['Target Minimum Order Quantity'])):,}")
        if source.get("Target Pack Quantity"):
            quantity_terms.append(f"pack {int(float(source['Target Pack Quantity'])):,}")
        qty = " | ".join(quantity_terms)
        costs = f"{source.get('Currency') or ''} {float(source.get('Current Build Cost') or 0):,.2f} / {float(source.get('Optimized Build Cost') or 0):,.2f}"
        savings = float(source.get("Estimated Run Savings") or 0) - max(0.0, float(adjustments.get(str(source.get("Opportunity ID") or "")) or 0.0))
        guardrails = " · ".join(str(source.get(key) or "") for key in ("Lifecycle Guardrail", "Compliance Guardrail", "Stock Guardrail", "Supplier Coverage Guardrail", "Lead Time Guardrail"))
        evidence = " · ".join(filter(None, [
            str(source.get("Current Packaging") or ""),
            str(source.get("Target Packaging") or ""),
            str(source.get("Current Price Evidence") or ""),
            str(source.get("Target Price Evidence") or ""),
            str(source.get("Reason") or ""),
        ]))
        values = [
            str(source.get("Part Number") or ""), str(source.get("Lever") or source.get("Category") or ""),
            str(source.get("Recommended Part Number") or ""),
            f"{source.get('Current Supplier') or ''} to {source.get('Supplier') or ''}", qty, costs,
            f"{source.get('Currency') or ''} {savings:,.2f}", guardrails, evidence,
        ]
        table_rows.append([Paragraph(escape(_pdf_text(_cell(value))), body_style) for value in values])
    widths = [0.85 * inch, 0.85 * inch, 0.95 * inch, 1.2 * inch, 0.6 * inch, 1.0 * inch, 0.75 * inch, 1.2 * inch, 2.5 * inch]
    table = Table(table_rows, repeatRows=1, colWidths=widths)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1D4ED8")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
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
