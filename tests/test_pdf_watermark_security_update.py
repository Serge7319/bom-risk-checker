from io import BytesIO

from pypdf import PdfReader
from reportlab.pdfgen import canvas

from src.pdf_entitlements import add_student_edition_watermark


def test_watermark_preserves_each_page():
    buffer = BytesIO()
    document = canvas.Canvas(buffer)
    for label in ("First page", "Second page"):
        document.drawString(50, 700, label)
        document.showPage()
    document.save()
    original = buffer.getvalue()

    assert add_student_edition_watermark(original, False) == original
    result = add_student_edition_watermark(original, True)
    pages = PdfReader(BytesIO(result)).pages
    assert len(pages) == 2
    for page, label in zip(pages, ("First page", "Second page")):
        text = page.extract_text()
        assert label in text
        assert "STUDENT EDITION" in text
