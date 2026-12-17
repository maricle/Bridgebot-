from pathlib import Path


def test_portal_kleba():
    html = (Path(__file__).resolve().parents[1] / "static/dashboard.html").read_text(encoding="utf8")
    assert 'href="https://www.klebadev.com/helpdesk/atencion-al-cliente-1" target="_blank" rel="noopener noreferrer"' in html
    assert 'href="mailto:customer-care@klebadev.odoo.com?subject=BridgeBot' in html
    assert 'id="form-soporte"' not in html
