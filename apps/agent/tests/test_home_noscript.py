"""<noscript> der Startseite (GEO, Team 11.11.2026): Crawler ohne JavaScript bekommen genau den
sichtbaren Hero-Text, nichts darüber hinaus (kein Cloaking). Der Test hält beides gleich."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[3] / "web"


def _hero(html: str, lang: str) -> dict:
    keys = ("hero.h", "hero.sub", "hero.p1", "hero.p2", "hero.p3", "hero.works")
    out = {}
    for k in keys:
        vals = re.findall(rf"'{re.escape(k)}': '([^']*)'", html)
        out[k] = vals[0] if lang == "de" else vals[1]
    return out


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_noscript_mirrors_visible_hero(page):
    html = (WEB / page).read_text()
    blocks = re.findall(r"<noscript>(.*?)</noscript>", html, re.S)
    assert len(blocks) == 1
    ns = blocks[0]
    for lang in ("de", "en"):
        part = re.search(rf'<div lang="{lang}">(.*?)</div>', ns, re.S).group(1)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", part))
        for k, v in _hero(html, lang).items():
            if k == "hero.works":
                v = v[0].upper() + v[1:]
            assert v in text, (lang, k)
        # nur Links, die die Seite auch sichtbar hat
        for href in re.findall(r'href="([^"]+)"', part):
            assert href.split("?")[0] in {"/setup", "/datenschutz", "/impressum", "/privacy", "/imprint"}, href
    assert "keyword" not in ns.lower()
