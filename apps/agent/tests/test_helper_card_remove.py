"""Helfer-Karte entfernbar (Produktentscheidung 20.10.2026): ein Helfer, der sein Board leert, steht danach nicht
mehr als Karte auf der Call-Seite. Ursache: die CLI als Haupt-Agent publiziert Helfer-Boards roh
(lokaler Relay bzw. Pump, ohne normalize_board des Servers); die Seite leerte "fertig" nur beim
Haupt-Board, beim Helfer-Board blieb eine Karte "macht gerade: fertig" stehen (mit Zustand aus den
Hooks auch im Board-Cache und damit nach jedem Neuladen). E2E: tests/e2e/helper_card_remove_ui.py."""

from __future__ import annotations

import re
from pathlib import Path

from agent import board as board_mod
from agent.boardcache import BoardCache

WEB = Path(__file__).resolve().parents[3] / "web" / "voice.html"


def _web_done_words() -> set[str]:
    m = re.search(r"const VH_DONE_RE = /\^\(([^)]*)\)", WEB.read_text())
    assert m, "VH_DONE_RE fehlt in voice.html"
    return set(m[1].split("|"))


def test_page_clears_like_server():
    """Gleiche Wörter wie board._DONE_WORDS: was der Server als leer behandelt, zeigt die Seite nicht."""
    assert _web_done_words() == board_mod._DONE_WORDS


def test_helper_board_uses_done_words():
    """Helfer-Board (vhOppSubOn) wendet die Wörter an, nicht nur das Haupt-Board."""
    src = WEB.read_text()
    body = src[src.index("function vhOppSubOn("):src.index("function vhOppBoardOn(")]
    assert "VH_DONE_RE.test(b.doing)" in body
    main = src[src.index("function vhOppBoardOn("):src.index("function vhOppLogOn(")]
    assert "VH_DONE_RE.test(b.doing)" in main


def test_server_treats_fertig_as_empty_helper_board():
    """Server-Seite (Positivkontrolle): "fertig" ohne Einträge ist leer, ohne Zustand fällt das
    Paket aus dem Cache."""
    assert board_mod.normalize_board({"doing": "fertig", "open": [], "done": []}) is None
    c = BoardCache()
    c.note("operator.status", "cli-op", b'{"sub": "Box: Lab", "doing": "Lab misst", "open": ["x"]}')
    assert any(b'"Box: Lab"' in p for _t, p in c.replay())
    c.note("operator.status", "cli-op", b'{"sub": "Box: Lab", "doing": "fertig", "open": [], "done": []}')
    assert not any(b'"Box: Lab"' in p for _t, p in c.replay())
