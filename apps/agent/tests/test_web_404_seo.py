"""Echte 404-Seite, robots.txt, sitemap.xml und SEO-Basis (v4 #13, agent #18).

Caddy liefert voice.html nur noch für die Client-Routen der Startseite (/, /en/, /r/*);
jeder andere Pfad ohne Datei bekommt HTTP 404 mit web/404.html. Positivkontrolle:
scripts/caddy_route_check.py fährt das Caddyfile von origin/main und das neue gegen
dasselbe web/ und vergleicht jeden abgeleiteten Pfad (läuft hier nur mit Caddy-Binary,
VH_CADDY=/pfad/caddy oder caddy im PATH).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
CADDY = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
BASE = "https://voicehook.ai"


def _check_mod():
    spec = importlib.util.spec_from_file_location("caddy_route_check",
                                                  ROOT / "scripts" / "caddy_route_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_caddyfile_spa_matcher_and_404_handling():
    assert "try_files {path} /voice.html" not in CADDY, "kein Fallback mehr für jeden Pfad"
    m = re.search(r"^\s*@spa path (.+?)\s*(#|$)", CADDY, re.M)
    assert m and m.group(1).split() == ["/", "/en/", "/r/*"]
    assert re.search(r"^\s*rewrite @spa /voice\.html$", CADDY, re.M)
    errs = CADDY[CADDY.index("handle_errors {"):]
    assert "@404 expression {err.status_code} == 404" in errs  # 502 der API bleibt unverändert
    assert "rewrite @404 /404.html" in errs and "file_server @404" in errs
    assert "root /var/www/voicehook" in errs
    # Scanner-Proben bleiben eine leere 404 (respond, kein Fehler -> nicht die 404-Seite)
    assert re.search(r"handle @probe \{\s*respond 404\s*\}", CADDY)


def test_robots_blocks_api_and_rooms_and_names_sitemap():
    lines = (WEB / "robots.txt").read_text().splitlines()
    assert "User-agent: *" in lines
    for p in ("/api/", "/r/", "/mcp"):
        assert f"Disallow: {p}" in lines
    assert f"Sitemap: {BASE}/sitemap.xml" in lines
    assert "Disallow: /" not in lines  # Öffentliches bleibt erlaubt


def test_sitemap_is_valid_xml_with_public_pages():
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9", "x": "http://www.w3.org/1999/xhtml"}
    root = ET.parse(WEB / "sitemap.xml").getroot()
    urls = {u.find("s:loc", ns).text: u for u in root.findall("s:url", ns)}
    want = ["/", "/en", "/docs/mcp", "/setup", "/agent/SKILL.md", "/agent/mcp/SKILL.md"]
    guides = sorted(str(f.relative_to(WEB))[:-5] for d in ("guides", "anleitung") for f in (WEB / d).glob("*.html"))
    assert len(guides) == 12
    assert sorted(urls) == sorted([BASE + p for p in want] + [f"{BASE}/{g}" for g in guides])
    # nur indexierbare Seiten: keine mit noindex. /setup: Produktentscheidung 09.10. „noindex bleibt“,
    # neu 11.11. „noindex weg“ (Text an SKILL.md angeglichen, kommt in die Sitemap).
    pages = {"/": "voice.html", "/en": "en.html", "/docs/mcp": "docs/mcp.html", "/setup": "setup.html",
             "/agent/SKILL.md": "agent/SKILL.md", "/agent/mcp/SKILL.md": "agent/mcp/SKILL.md"}
    for p in want:
        assert 'name="robots" content="noindex' not in (WEB / pages[p]).read_text(), p
    for p in ("/", "/en"):
        alt = {a.get("hreflang"): a.get("href") for a in urls[BASE + p].findall("x:link", ns)}
        assert alt == {"de": BASE + "/", "en": BASE + "/en", "x-default": BASE + "/"}
    for bad in ("/login", "/r/", "/api/", "/aufladen", "/privacy", "/datenschutz",
                "/imprint", "/impressum"):
        assert not any(u.startswith(BASE + bad) for u in urls), bad


def test_404_page_is_local_bilingual_and_plain():
    html = (WEB / "404.html").read_text()
    assert not re.search(r"(src|href)=\"(https?:)?//", html), "keine externen Ressourcen"
    assert "@import" not in html and "url(" not in html
    assert 'data-lang="de"' in html and 'data-lang="en"' in html
    assert 'href="/"' in html and 'href="/en"' in html
    assert "Seite nicht gefunden" in html and "Page not found" in html
    assert '<meta name="robots" content="noindex">' in html
    assert not re.search("[–—]", html), "keine Gedankenstriche"
    assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", html), "keine Emojis"


def _ld(html: str) -> dict:
    head = html[: html.index("</head>")]
    blocks = re.findall(r'<script type="application/ld\+json">(.+?)</script>', head)
    assert len(blocks) == 1
    return json.loads(blocks[0])


@pytest.mark.parametrize("page,url,lang", [("voice.html", BASE + "/", "de"),
                                           ("en.html", BASE + "/en", "en")])
def test_home_pages_have_canonical_jsonld_and_one_h1(page, url, lang):
    html = (WEB / page).read_text()
    head = html[: html.index("</head>")]
    assert re.findall(r'<link rel="canonical" href="([^"]+)">', head) == [url]
    ld = _ld(html)
    assert ld["@type"] == "WebApplication" and ld["name"] == "voicehook.ai"
    assert ld["url"] == url and ld["inLanguage"] == lang
    assert ld["applicationCategory"] and ld["description"]
    assert ld["offers"]["priceCurrency"] == "EUR" and "10 EUR" in ld["offers"]["description"]
    h1 = re.findall(r"<h1[^>]*>.*?</h1>", html)
    assert h1 == ['<h1 class="vh-sr-only">voicehook.ai: one board for all your coding agents. Talk with your agents.</h1>']
    assert re.search(r"\.vh-sr-only \{ position: absolute; width: 1px; height: 1px;.*clip:", head)


def test_prepaid_offer_is_backed_by_pricing():
    from agent.billing import pricing
    assert pricing.MIN_TOPUP_EUR == 10  # JSON-LD nennt "ab 10 EUR"


def test_route_check_derives_paths_from_sources():
    mod = _check_mod()
    mod.OLD_TPL = CADDY
    cases = {(m, p) for m, p, _ in mod.all_cases()}
    for need in [("GET", "/api/token"), ("POST", "/mcp"), ("GET", "/mcp"), ("POST", "/api/csp-report"),
                 ("GET", "/r/voicehook-review-room-DEMO?invite=x&lang=en&go=1"),
                 ("GET", "/r/swift-keen-lucid-R5QC?invite=x&lang=en"), ("GET", "/r/x?op_invite=y"),
                 ("GET", "/brand/voicehook-icon.png"), ("GET", "/brand/voicehook-icon.svg"),
                 ("GET", "/agent/SKILL.md"), ("GET", "/agent/mcp/SKILL.md"), ("GET", "/agent/MULTI-AGENT.md"),
                 ("GET", "/.well-known/security.txt"), ("GET", "/aufladen?topup=cancel"),
                 ("GET", "/security"), ("GET", "/docs/mcp")]:
        assert need in cases, need


def _caddy_bin() -> str | None:
    return os.environ.get("VH_CADDY") or shutil.which("caddy")


@pytest.mark.skipif(not _caddy_bin(), reason="Caddy-Binary fehlt (VH_CADDY=/pfad/caddy)")
def test_positive_control_old_vs_new_caddyfile():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "caddy_route_check.py"),
                        "--caddy", _caddy_bin(), "--old", "-"], capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_caddy_api_down_answers_json_not_empty_502():
    """P0 10.10.: Neustart länger als lb_try_duration -> /mcp gültiges JSON-RPC, /api/bridge/*
    JSON, je 503 + Retry-After 2 (echt geprüft: tests/e2e/caddy_api_down.py)."""
    errs = CADDY[CADDY.index("handle_errors {"):]
    assert '@mcp_down expression `{err.status_code} >= 502 && {path} == "/mcp"`' in errs
    assert '"jsonrpc":"2.0","id":null,"error":{"code":-32000,"message":"temporarily unavailable, retry in 2 s"}' in errs
    assert '{"error":"temporarily unavailable, retry in 2 s","retry_after":2}' in errs
    assert errs.count("Retry-After 2") == 2 and errs.count("` 503") == 2


def test_setup_is_indexable_and_matches_skill():
    """/setup (Produktentscheidung 11.11. „noindex weg“): indexierbar, mit canonical, Ablaufzeit und Einladung wie SKILL.md."""
    html = (WEB / "setup.html").read_text()
    head = html[: html.index("</head>")]
    assert "noindex" not in head
    assert '<link rel="canonical" href="https://voicehook.ai/setup">' in head
    assert re.search(r'<meta name="description" content="[^"]{50,160}">', head)
    assert "30 Minuten" in html and "30 minutes" in html  # REFERENCE.md: 30 min ungeöffnet
    assert "Stunde ab" not in html and "one hour" not in html
    assert "https://voicehook.ai/mcp" in html and 'href="/docs/mcp"' in html
    for cmd in ("say", "next", "status", "activity", "show", "decide", "leave"):
        assert f"<code>{cmd}" in html, cmd
    # Beispiel-Einladung = echter Text der Startseite (invite.msg in voice.html)
    assert "Kannst du bitte meinem Voice-Call auf voicehook.ai beitreten?" in (WEB / "voice.html").read_text()
    assert "Kannst du bitte meinem Voice-Call auf voicehook.ai beitreten?" in html


def test_llms_txt_links_only_existing_public_files():
    """llms.txt (llmstxt.org): H1, Kurzbeschreibung, nur Links auf echte, öffentliche Dateien/Seiten."""
    txt = (WEB / "llms.txt").read_text()
    assert txt.startswith("# voicehook.ai\n") and "\n> " in txt
    assert "invite=" not in txt.replace("?invite=…", "")  # nie ein echter Einladungscode
    files = {**{f"/{str(f.relative_to(WEB))[:-5]}": str(f.relative_to(WEB)) for d in ("guides", "anleitung") for f in (WEB / d).glob("*.html")},
             "/agent/SKILL.md": "agent/SKILL.md", "/agent/mcp/SKILL.md": "agent/mcp/SKILL.md",
             "/agent/REFERENCE.md": "agent/REFERENCE.md", "/agent/OPERATOR-PROTOCOL.md": "agent/OPERATOR-PROTOCOL.md",
             "/agent/MULTI-AGENT.md": "agent/MULTI-AGENT.md", "/": "voice.html", "/en": "en.html",
             "/setup": "setup.html", "/docs/mcp": "docs/mcp.html", "/privacy": "privacy.html",
             "/datenschutz": "datenschutz.html", "/imprint": "imprint.html", "/impressum": "impressum.html"}
    links = re.findall(r"\]\((https://voicehook\.ai[^)]*)\)", txt)
    assert links
    for url in links:
        path = url[len(BASE):] or "/"
        assert path in files and (WEB / files[path]).is_file(), url



def test_indexnow_key_file():
    """IndexNow (Bing, Yandex, Seznam …): genau eine Schlüsseldatei im Web-Root, Inhalt = Dateiname.
    Der Schlüssel ist laut Protokoll öffentlich und kein Geheimnis."""
    keys = [p for p in WEB.glob("*.txt") if re.fullmatch(r"[0-9a-f]{32}\.txt", p.name)]
    assert len(keys) == 1
    assert keys[0].read_text() == keys[0].stem


def test_guides_are_built_and_linked():
    """Anleitungs-Seiten (GEO): aktuell gebaut, hreflang-Paare, nur echte interne Links, Caddy-Route."""
    import subprocess
    import sys as _sys
    r = subprocess.run([_sys.executable, str(ROOT / "scripts" / "geo" / "build_guides.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
    assert re.search(r"^\s*@guides path_regexp guides \^/\(guides\|anleitung\)/\[a-z0-9-\]\+\$", CADDY, re.M)
    assert re.search(r"^\s*rewrite @guides \{path\}\.html$", CADDY, re.M)
    for f in [*(WEB / "guides").glob("*.html"), *(WEB / "anleitung").glob("*.html")]:
        h = f.read_text()
        assert "noindex" not in h
        assert len(re.findall(r'hreflang="(?:de|en|x-default)"', h)) == 3, f.name
        for href in re.findall(r'href="(/[^"#]*)"', h):
            path = href.split("?")[0]
            cands = [WEB / path.lstrip("/"), WEB / (path.lstrip("/") + ".html"), WEB / "voice.html"]
            ok = path in ("/", "/en", "/setup", "/docs/mcp", "/account", "/favicon.png") or cands[0].is_file() or cands[1].is_file()
            assert ok, (f.name, href)


def test_every_guide_is_linked_from_setup_and_mcp_docs():
    """07.12.2026: Crawler holten die Ratgeber kaum, weil keine Seite sie verlinkte. Jeder Ratgeber steht als
    fester Link in /setup (Deutsch im HTML, Englisch im Sprachtext) und in /docs/mcp (Englisch)."""
    setup, docs = (WEB / "setup.html").read_text(), (WEB / "docs" / "mcp.html").read_text()
    de = sorted(f.stem for f in (WEB / "anleitung").glob("*.html"))
    en = sorted(f.stem for f in (WEB / "guides").glob("*.html"))
    assert len(de) == len(en) >= 6
    for slug in de:
        assert setup.count(f'href="/anleitung/{slug}"') == 1, slug
    for slug in en:
        assert setup.count(f'href="/guides/{slug}"') == 1, slug
        assert docs.count(f'href="/guides/{slug}"') == 1, slug
