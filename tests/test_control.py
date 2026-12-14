import re
from pathlib import Path
from fastapi.testclient import TestClient
from app import app
from ferrous.control import PAGE


def test_control_source_matches_embedded_page():
    assert Path("ferrous-control.html").read_text(encoding="utf-8") == PAGE


def test_control_served_with_per_response_csp():
    with TestClient(app) as c:
        a = c.get("/ferrous-control.html")
        b = c.get("/control")
        for r in (a, b):
            assert r.status_code == 200
            assert "Ferrous Control" in r.text
            assert "no-store" in r.headers["cache-control"]
            assert r.headers["x-frame-options"] == "DENY"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert "connect-src 'self'" in r.headers["content-security-policy"]
            assert "unsafe-inline" not in r.headers["content-security-policy"]
            nonces = re.findall(r'nonce="([^"]+)"', r.text)
            assert len(nonces) == 2 and nonces[0] == nonces[1]
            assert "nonce-" + nonces[0] in r.headers["content-security-policy"]
            assert "__FERROUS_NONCE__" not in r.text
        assert a.headers["content-security-policy"] != b.headers["content-security-policy"]
        assert c.get("/api/v1/admin/config").status_code == 401
