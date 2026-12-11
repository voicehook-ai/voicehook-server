"""Englische Startseite /en (09.10.2026): feste EN-Tags für Link-Vorschauen ohne JS.

web/en.html ist GENERIERT (scripts/build_en_page.py aus web/voice.html). Drift-Schutz:
nach jeder Änderung an voice.html muss en.html neu erzeugt werden, sonst ist CI rot.
"""

from __future__ import annotations

import importlib.util
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _gen():
    spec = importlib.util.spec_from_file_location("build_en_page", ROOT / "scripts" / "build_en_page.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _meta(html: str, attr: str, key: str) -> str:
    m = re.search(rf'<meta {attr}="{re.escape(key)}" content="([^"]*)">', html)
    assert m, f"{attr}={key} fehlt"
    return m.group(1)


def test_en_html_matches_generator():
    want = _gen().build((ROOT / "web" / "voice.html").read_text())
    got = (ROOT / "web" / "en.html").read_text()
    assert got == want, "web/en.html veraltet: python3 scripts/build_en_page.py"


def test_en_head_has_static_english_tags():
    html = (ROOT / "web" / "en.html").read_text()
    head = html[: html.index("</head>")]
    assert html.startswith('<!DOCTYPE html>\n<html lang="en">')
    assert _meta(head, "property", "og:url") == "https://voicehook.ai/en"
    assert _meta(head, "property", "og:image") == "https://voicehook.ai/img/og-en.png"
    assert _meta(head, "name", "twitter:image") == "https://voicehook.ai/img/og-en.png"
    assert _meta(head, "property", "og:locale") == "en_US"
    assert _meta(head, "property", "og:title") == "voicehook: one board for all your coding agents"
    desc = _meta(head, "property", "og:description")
    assert desc == _meta(head, "name", "description") == _meta(head, "name", "twitter:description")
    assert "KI" not in desc and "Sprich" not in desc
    for k in ("og:description", "og:title", "og:image:alt"):
        v = _meta(head, "property", k)
        assert "—" not in v and "–" not in v, k
    assert "lang = 'en';" in html  # Seite startet englisch wie ?lang=en


def test_hreflang_pair_on_both_pages():
    for name in ("voice.html", "en.html"):
        head = (ROOT / "web" / name).read_text().split("</head>")[0]
        assert '<link rel="alternate" hreflang="de" href="https://voicehook.ai/">' in head, name
        assert '<link rel="alternate" hreflang="en" href="https://voicehook.ai/en">' in head, name
        assert '<link rel="alternate" hreflang="x-default" href="https://voicehook.ai/">' in head, name


def test_og_en_image_is_1200x630_png():
    data = (ROOT / "web" / "img" / "og-en.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (1200, 630)


def test_caddy_routes_en():
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    assert "rewrite /en /en.html" in cf
