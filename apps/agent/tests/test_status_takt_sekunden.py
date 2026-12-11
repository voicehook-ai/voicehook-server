"""Update-Takt in Sekunden und die Takt-Frage trotz gemerktem "Nur auf Frage" (Produktentscheidung 16.10.2026,
Raum FX3U): Inhaber wollte alle 15 Sekunden ein Update, der kürzeste Takt war 1 Minute. Und Delta
fragte nie, weil der Browser die gemerkte Stufe "ask" beim Join schickte (Log: `regler
stufe=ask` 0,6 s nach dem Join) und jede Regler-Wahl als Antwort zählt. "ask" ist der
Ausgangszustand: gemerkt zählt es nicht als Antwort, Delta fragt in jedem Call einmal."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent.statustakt import (
    StatusTakt,
    confirm,
    every_sec,
    interval_s,
    parse_takt,
    question,
    sec_mode,
    stage_of,
)
from agent.tests.test_status_takt import Clock, _poll, _takt

ROOT = Path(__file__).resolve().parents[3]


# ── Sekunden-Takt ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("text", "mode"), [
    ("Alle 15 Sekunden.", "sec:15"), ("Alle fünfzehn Sekunden, bitte.", "sec:15"),
    ("Every 15 seconds.", "sec:15"), ("every thirty seconds please", "sec:30"),
    ("Alle 20 Sek.", "sec:20"), ("Alle 60 Sekunden.", "minute"),
])
def test_parse_seconds(text: str, mode: str) -> None:
    assert parse_takt(text) == mode

@pytest.fixture(autouse=True)
def _takt_frage_alt(monkeypatch):
    """Alte Takt-Frage (Default aus + einmalige Frage) bleibt per Env schaltbar und getestet;
    der neue Default (1 Min, keine Frage) steht in test_takt_minute_default.py."""
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_ASK", "1")



def test_parse_bare_seconds_only_after_question_and_minimum() -> None:
    assert parse_takt("Fünfzehn Sekunden.") is None            # Zeitangabe, keine Umstellung
    assert parse_takt("Fünfzehn Sekunden.", answer=True) == "sec:15"
    assert parse_takt("In zwanzig Sekunden bin ich zurück.") is None
    assert parse_takt("Alle 5 Sekunden.") is None               # unter dem Minimum


def test_sec_mode_range() -> None:
    assert (sec_mode(15), sec_mode(10), sec_mode(59), sec_mode(60), sec_mode(9), sec_mode(True)) == (
        "sec:15", "sec:10", "sec:59", "minute", None, None)
    assert every_sec("sec:15") == 15 and every_sec("minute") is None and every_sec("min:10") is None
    assert interval_s("sec:15") == 15.0
    assert stage_of("sec:15", True) is None


def test_confirm_seconds(monkeypatch) -> None:  # noqa: ANN001
    assert confirm("sec:15") == "Alles klar, ab jetzt alle 15 Sekunden ein kurzes Update."
    from agent import lang as call_lang
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert confirm("sec:15") == "Alright, from now on a short update every 15 seconds."


def test_seconds_interval_ticks_and_state() -> None:
    t, c = _takt()
    t.set_mode("sec:15")
    assert t.state() == {"stage": None, "every_min": None, "every_sec": 15, "user_set": True,
                         "active": True}
    t.on_board({"doing": "baut A", "done": []})
    c.t += 14
    assert _poll(t) is None
    c.t += 1
    assert _poll(t) == ("update", ("doing", "baut A"))
    c.t += 15
    t.on_board({"doing": "baut B", "done": []})
    assert _poll(t) == ("update", ("doing", "baut B"))


def test_set_every_sec_from_browser() -> None:
    t = StatusTakt(Clock())
    assert t.set_every_sec(15) is True and t.mode == "sec:15" and t.user_set
    assert t.set_every_sec(60) is True and t.mode == "minute"
    assert t.set_every_sec(5) is False and t.set_every_sec("15") is False and t.set_every_sec(True) is False
    assert t.mode == "minute"


def test_question_offers_seconds(monkeypatch) -> None:  # noqa: ANN001
    assert "alle 15 Sekunden, jede Minute, alle fünf Minuten" in question("Claude")
    from agent import lang as call_lang
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert "every 15 seconds, every minute, every five minutes" in question("Claude")


# ── Gemerktes "Nur auf Frage" unterdrückt die Takt-Frage nicht ─────────────────────────
@pytest.mark.parametrize("page", ["web/voice.html", "web/en.html"])
def test_browser_replays_any_stored_value(page: str) -> None:
    """Seit 19.10. (Default 1 Min, keine Takt-Frage) ist auch ein gemerktes "ask" eine echte
    Wahl und wird gesendet; alte Werte (vh-takt-v1) gelten nicht mehr."""
    html = (ROOT / page).read_text()
    body = re.search(r"function vhTaktOnState\(o\) \{(.*?)\n\}", html, re.S).group(1)
    assert "if (o.user_set !== true && stored) {" in body, page
    assert "const VH_TAKT_KEY = 'vh-takt-v2';" in html, page
    # Sekunden-Takt als Extra-Pill: Wert 'sec:N' gemerkt, an den Worker als every_sec
    assert "every_sec" in html and "'sec:'" in html, page


def test_worker_default_still_asks_once() -> None:
    """Ohne Regler-Wahl (gemerktes ask wird nicht mehr gesendet) fragt Delta einmal."""
    t, c = _takt()
    c.t += 30
    assert _poll(t) is not None and t.asked is True
