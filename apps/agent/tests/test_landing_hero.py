"""Erste Bildschirmseite der Startseite (Paket B, Positionierung Produktentscheidung 22.10.2026).

Prüft statisch an web/voice.html (en.html ist daraus generiert, test_en_page.py):
  1. Kopfzeile, Kleingedrucktes, Unterzeile, drei Punkte und Agenten-Zeile wörtlich in DE und EN,
     ohne Gedankenstriche.
  2. Schaubild des Boards (Produktentscheidung 01.12.2026, Variante C statt Call-Clip): <img> mit festen Maßen,
     Alt-Text und Bild je Sprache; Dateien da, PNG, <= 150 KB; kein Video und kein Clip-Skript mehr.
  3. "Deine KI hinzufügen" ist für alle der Hauptknopf (Tausch nicht mehr an html.vh-dev gebunden).
Jede Prüfung hat eine Positivkontrolle: dieselbe Funktion schlägt auf einer verdorbenen Kopie an.
Rendering und Überlappung prüft tests/e2e/purpose_banner.py im Browser.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
HTML = (WEB / "voice.html").read_text(encoding="utf-8")

WANT = {
    "de": {
        "hero.h": "5 Tage Arbeit in 2.",
        "hero.fine": "Aus meinem Alltag als Entwickler",
        "hero.sub": "Ein Board für alle deine Coding-Agenten: wer arbeitet, wer hängt, welche Entscheidung "
                    "auf dich wartet. Du antwortest per Stimme, sie arbeiten weiter.",
        "hero.p1": "Status und Aufgaben jeder Session an einem Ort",
        "hero.p2": "Offene Entscheidungen gesammelt, in Sekunden beantwortet",
        "hero.p3": "Ein Koordinator, mit dem du sprichst, statt fünf Terminals",
        "hero.works": "funktioniert mit Claude Code, Codex, Cursor, jedem Agent mit MCP",
    },
    "en": {
        "hero.h": "5 days of work in 2.",
        "hero.fine": "From my day-to-day as a developer",
        "hero.sub": "One board for all your coding agents: who is working, who is stuck, which decision "
                    "is waiting on you. You answer by voice, they keep working.",
        "hero.p1": "Status and tasks of every session in one place",
        "hero.p2": "Open decisions collected, answered in seconds",
        "hero.p3": "A coordinator you talk to instead of five terminals",
        "hero.works": "works with Claude Code, Codex, Cursor, any agent with MCP",
    },
}


def hero_texts(html: str) -> dict[str, dict[str, str]]:
    """hero.* aus den Object.assign(D.de|D.en, {...})-Blöcken."""
    out: dict[str, dict[str, str]] = {"de": {}, "en": {}}
    for lang, body in re.findall(r"Object\.assign\(D\.(de|en), \{(.*?)\n  \}\);", html, re.S):
        for k, v in re.findall(r"'(hero\.[a-z0-9]+)': '((?:[^'\\]|\\.)*)'", body):
            out[lang][k] = v
    return out


def text_problems(html: str) -> list[str]:
    got = hero_texts(html)
    bad = []
    for lang, want in WANT.items():
        for k, v in want.items():
            if got[lang].get(k) != v:
                bad.append(f"{lang} {k}: {got[lang].get(k)!r}")
    for lang in got:
        for k, v in got[lang].items():
            if "–" in v or "—" in v:
                bad.append(f"{lang} {k}: Gedankenstrich")
    return bad


def image_problems(html: str) -> list[str]:
    m = re.search(r'<img id="vh-hero-img"([^>]*)>', html)
    if not m:
        return ["kein #vh-hero-img"]
    attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
    bad = [a for a in ("src", "width", "height", "alt", "data-i18n-src", "data-i18n-alt") if not attrs.get(a)]
    if (attrs.get("width"), attrs.get("height")) != ("720", "284"):
        bad.append("Maße")   # feste Maße: kein Springen der Karte beim Laden
    if "['data-i18n-src', 'src']" not in html or "['data-i18n-alt', 'alt']" not in html:
        bad.append("i18n-Attribut src/alt fehlt")
    srcs = {attrs.get("src", "")} | set(re.findall(r"'hero\.img': '([^']+)'", html))
    if len(srcs) != 2:
        bad.append(f"Bild je Sprache {sorted(srcs)}")
    for s in sorted(srcs):
        f = WEB / s.lstrip("/")
        if not f.is_file():
            bad.append(f"Bild fehlt {f}")
        elif f.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n" or f.stat().st_size > 150_000:
            bad.append(f"kein PNG oder zu groß {f}")
    for alt in re.findall(r"'hero\.clip': '([^']+)'", html):
        if re.search(PERSON_NAMES, alt) or any(c in alt for c in "–—"):
            bad.append(f"Alt-Text {alt!r}")
    if re.search(r"<video|vh-hero-video|vh-hero-cap|call-clip|var CUES", html):
        bad.append("Clip-Reste")
    return bad


# Keine Personennamen im Alt-Text (Produktentscheidung 22.10.: neutral formulieren, DE und EN)
PERSON_NAMES = r"\b(?:Inhaber|Inhabers|Olli|Spitzkat|Samuel)\b"


def swap_problems(html: str) -> list[str]:
    bad = []
    if "html.vh-dev body.vh-first-visit #btn-vh-call" in html or ".vh-dev:not(.vhm-call) body.vh-first-visit" in html:
        bad.append("Knopf-Tausch noch an vh-dev gebunden")
    if "\nbody.vh-first-visit #btn-vh-call:not(.on){order:-1;" not in html:
        bad.append("Desktop: Call-Knopf nicht vorn")
    if "html.vh-phone:not(.vhm-call) body.vh-first-visit #btn-vh-call:not(.on){order:1;" not in html:
        bad.append("Handy: Call-Knopf nicht oben")
    return bad


def test_hero_texts_exact():
    assert text_problems(HTML) == []


def test_hero_texts_positive_control():
    assert text_problems(HTML.replace("'5 Tage Arbeit in 2.'", "'5 Tage Arbeit in 3.'"))
    assert text_problems(HTML.replace("Offene Entscheidungen gesammelt, in Sekunden beantwortet", "Bugfix gesagt – Bugfix live"))


def test_board_image_attributes_and_files():
    assert image_problems(HTML) == []


def test_board_image_positive_control():
    assert "Maße" in image_problems(HTML.replace('width="720" height="284"', 'width="720" height="300"'))
    assert image_problems(HTML.replace("'/img/landing/board-de.png'", "'/img/landing/fehlt.png'"))
    assert image_problems(HTML.replace("/img/landing/board-de.png", "/img/landing/board-en.png"))
    assert "Clip-Reste" in image_problems(HTML + "<video>")
    assert image_problems(HTML.replace("Schaubild: Board", "Inhabers Board"))


def test_add_your_ai_is_primary_for_everyone():
    assert swap_problems(HTML) == []


def test_swap_positive_control():
    broken = HTML.replace("\nbody.vh-first-visit #btn-vh-call:not(.on){order:-1;",
                          "\nhtml.vh-dev body.vh-first-visit #btn-vh-call:not(.on){order:-1;")
    assert swap_problems(broken)
