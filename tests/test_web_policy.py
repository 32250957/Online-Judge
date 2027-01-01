"""Browser policies, local math and production deployment compatibility."""
import io
from pathlib import Path
import re
import runpy
import subprocess

from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_csp_and_https_only_hsts(app_main, db):
    with TestClient(app_main.app, base_url="https://testserver") as browser:
        home = browser.get("/")
        assert home.headers["strict-transport-security"] == "max-age=31536000"
        assert home.headers["x-frame-options"] == "DENY"
        policy = home.headers["content-security-policy"]
        assert "object-src 'none'" in policy and "script-src-attr 'none'" in policy
        assert "frame-ancestors 'none'" in policy and "connect-src 'self'" in policy
        sources = re.search("script-src ([^;]+)", policy)[1]
        assert "'unsafe-inline'" not in sources and "'unsafe-eval'" not in sources
        nonce = re.search(r"'nonce-([^']+)'", sources)[1]
        assert f'nonce="{nonce}"' in home.text and nonce not in browser.get("/").text
        assert 'src="/static/mathjax/es5/tex-svg.js"' in home.text
        assert "cdn.jsdelivr.net" not in home.text
        login = browser.get("/login")
        assert "tex-svg.js" not in login.text
        assert "'self'" not in re.search("script-src ([^;]+)", login.headers["content-security-policy"])[1]
        denied = browser.post("/login", data={})
        assert denied.status_code == 403
        assert "strict-transport-security" in denied.headers
    with TestClient(app_main.app) as browser:
        assert "strict-transport-security" not in browser.get("/").headers


def test_disclosure_and_crawler_text(app_main, db, monkeypatch):
    monkeypatch.setenv("OJ_SECURITY_EMAIL", "security@example.org")
    with TestClient(app_main.app) as client:
        for path in ["/.well-known/security.txt", "/robots.txt"]:
            r = client.get(path)
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
            assert client.head(path).status_code == 200
            if path == "/robots.txt":
                assert "User-agent: *" in r.text and "Disallow: /admin" in r.text
            else:
                assert "Contact: mailto:security@example.org\n" in r.text and "Expires: " in r.text
        monkeypatch.setenv("OJ_SECURITY_EMAIL", "invalid")
        assert client.get("/.well-known/security.txt").status_code == 503


def test_math_installer_fails_closed(tmp_path):
    installer = runpy.run_path(str(ROOT / "deploy/install-math.py"))
    version, digest = installer["package"]()
    assert version.startswith("3.") and digest.startswith("sha512-")
    with pytest.raises(ValueError, match="integrity"):
        installer["install"](tmp_path, lambda *a, **kw: io.BytesIO(b"invalid package"))
    assert not list(tmp_path.iterdir())


def test_templates_and_updater_cover_script_policy():
    script = (ROOT / "deploy/update-web-ops.sh").read_text()
    files = script.split("web_files=(", 1)[1].split("\n)", 1)[0]
    paths = subprocess.check_output(["bash", "-c", 'set -f; printf "%s\\n" ' + files.replace("\n", " ")], text=True).splitlines()
    assert "app/static/admin-danger-confirm.js" in paths
    for html in (ROOT / "app/templates").rglob("*.html"):
        page = html.read_text()
        assert not re.search(r"\son\w+\s*=|<script\s*>|<script[^>]*src=[\"']https?://", page, re.I), html
        if "data-confirm=" in page or "request.state.script_nonce" in page:
            assert str(html.relative_to(ROOT)) in paths
    for name in ["install.sh", "update-web-ops.sh"]:
        assert "deploy/install-math.py" in (ROOT / "deploy" / name).read_text()


def test_nginx_upgrade_preserves_tls_directives():
    script = (ROOT / "deploy/update-web-ops.sh").read_text()
    directive = re.search(r"sed -E '([^']+server_tokens off;)'", script)[1]
    old = "server {\n  listen 443 ssl;\n  server_name oj.example.test;\n  ssl_certificate existing;\n}\n"
    updated = subprocess.check_output(["sed", "-E", directive], input=old, text=True)
    assert updated.replace("    server_tokens off;\n", "") == old and updated != old
