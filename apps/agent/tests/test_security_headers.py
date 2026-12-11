"""Security-Header (09.10.2026): Self-Host statt CDN, CSP Report-Only ohne Skript-Hashes.

Das Caddyfile hängt nicht an den Inline-Skripten: ein Web-PR mit geänderten Inline-Skripten
bleibt grün und löst keinen Caddy-Reload aus. scripts/csp_inline.py listet sie nur auf.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CADDY = ROOT / "infra" / "caddy" / "Caddyfile.tmpl"
sys.path.insert(0, str(ROOT / "scripts"))
import csp_inline  # noqa: E402


def _header(name: str) -> str:
    m = re.search(rf"^\s*{re.escape(name)} (.+)$", CADDY.read_text(), re.M)
    assert m, f"{name} fehlt im Caddyfile"
    v = m.group(1)
    return v[1:-1] if v[:1] in "`\"" and v[-1:] == v[:1] else v


def test_csp_is_report_only_without_hashes():
    cf = CADDY.read_text()
    csp = _header("Content-Security-Policy-Report-Only")  # erst beobachten, scharf in eigenem PR
    assert "Content-Security-Policy " not in cf
    assert "sha256-" not in cf, "keine Hashes im Caddyfile (Web-PRs dürfen es nicht ändern)"
    # 19.10.: die Seite ist fast ganz inline (16 Blöcke), ohne 'unsafe-inline' kamen 17 Reports je Laden
    # (reiner Lärm, Report-Only). Scharf schalten erst nach dem Auslagern der Inline-Skripte (eigenes Paket).
    assert re.search(r"script-src ([^;]+)", csp).group(1) == "'self' 'unsafe-inline'"
    assert "font-src 'self' data:" in csp
    for d in ("default-src 'self'", "object-src 'none'", "base-uri 'self'", "form-action 'self'",
              "frame-ancestors 'self'", "connect-src 'self' wss://{vars.rtc} https://{vars.rtc}",
              "report-uri /api/csp-report"):
        assert d in csp, d
    assert "unsafe-eval" not in csp
    assert "vars rtc __SITE_RTC__" in cf
    # Nur report-uri: Chrome ignoriert report-uri, sobald report-to gesetzt ist (report-to kam im Test nie an).
    assert "report-to" not in csp and "Reporting-Endpoints" not in cf


def test_static_security_headers():
    assert _header("Strict-Transport-Security") == "max-age=31536000; includeSubDomains"
    assert _header("X-Content-Type-Options") == "nosniff"
    assert _header("Referrer-Policy") == "strict-origin-when-cross-origin"
    # SAMEORIGIN statt DENY: voice.html bettet /aufladen?embed=1 als iframe ein
    assert _header("X-Frame-Options") == "SAMEORIGIN"
    pp = _header("Permissions-Policy")
    assert "microphone=(self)" in pp and "display-capture=(self)" in pp and "camera=()" in pp


def test_inline_report_lists_scripts_and_never_fails(tmp_path):
    rows = csp_inline.inline_scripts()
    assert rows and any(r["type"] == "importmap" for r in rows)
    (tmp_path / "a.html").write_text("<!-- <script>x</script> --><script>let a = 1;</script><script src='/x.js'></script>")
    assert [r["bytes"] for r in csp_inline.inline_scripts(tmp_path)] == [10]
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "csp_inline.py")],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and "Inline-Skripte" in r.stdout


def test_no_third_party_scripts_and_vendor_has_licenses():
    for f in (p for p in (ROOT / "web").rglob("*.html") if "vendor" not in p.parts):
        html = f.read_text()
        assert not re.search(r"<script[^>]+src=[\"']?(https?:)?//", html), f.name
        assert "cdn.jsdelivr.net" not in html and "unpkg.com" not in html, f.name
    for d in ("livekit-client@2.22.3", "three@0.170.0"):
        assert (ROOT / "web" / "vendor" / d / "LICENSE").is_file(), d
    html = (ROOT / "web" / "voice.html").read_text()
    assert "/vendor/livekit-client@2.22.3/livekit-client.umd.js" in html
    assert '"three":"/vendor/three@0.170.0/three.module.js"' in html
