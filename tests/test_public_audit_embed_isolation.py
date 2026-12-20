from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_marketing_audit_embeds_are_sandboxed():
    for name in ("index.html", "free-audit/index.html"):
        html = (ROOT / "marketing-web" / name).read_text()
        frame = html[html.index('<iframe id='):].split("</iframe>", 1)[0]
        assert 'sandbox="' in frame
        assert 'allow="clipboard-write"' in frame
        assert 'referrerpolicy="origin"' in frame


def test_workspace_documents_cannot_render_in_frames():
    middleware = (ROOT / "apps/web/src/middleware.ts").read_text()
    assert '"sec-fetch-dest"' in middleware
    assert '"frame-ancestors \'none\'"' in middleware
    assert 'pathname === "/public-bom-audit"' in middleware
    assert 'pathname === "/free-audit"' in middleware
    assert 'audit.searchParams.set("embed", "true")' in middleware


def test_embedded_audit_does_not_use_workspace_session_or_navigate_in_frame():
    page = (ROOT / "apps/web/src/app/public-bom-audit/page.tsx").read_text()
    assert "embedded ? null : getSession()" in page
    assert 'target="_blank" rel="noopener noreferrer"' in page
