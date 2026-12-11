"""Link-Vorschau der Startseite (06.10.2026, LinkedIn-Launch).

`/` liefert web/voice.html (try_files-Fallback). Ohne og:/twitter:-Tags zeigte LinkedIn
weder Titel noch Bild noch Beschreibung; www.voicehook.ai hatte keinen Caddy-Site-Block.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _meta(html: str, attr: str, key: str) -> str:
    m = re.search(rf'<meta {attr}="{re.escape(key)}" content="([^"]*)">', html)
    assert m, f"{attr}={key} fehlt"
    return m.group(1)


def test_index_has_og_and_twitter_tags():
    html = (ROOT / "web" / "voice.html").read_text()
    head = html[: html.index("</head>")]
    assert _meta(head, "property", "og:title") == "voicehook: one board for all your coding agents"
    assert _meta(head, "property", "og:type") == "website"
    assert _meta(head, "property", "og:url") == "https://voicehook.ai/"
    assert _meta(head, "property", "og:image") == "https://voicehook.ai/img/og.png"
    assert _meta(head, "name", "twitter:card") == "summary_large_image"
    desc = _meta(head, "property", "og:description")
    assert desc and desc == _meta(head, "name", "description")
    for k in ("og:description", "og:title", "og:image:alt"):
        v = _meta(head, "property", k)
        assert "—" not in v and "–" not in v, k  # keine Gedankenstriche


def test_og_image_is_1200x630_png():
    data = (ROOT / "web" / "img" / "og.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    assert (w, h) == (1200, 630)


def test_www_redirects_to_apex():
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    assert "www.__SITE_MAIN__ {" in cf
    assert "redir https://__SITE_MAIN__{uri} permanent" in cf
