"""Delta wiederholt sich nicht (P1, Produktentscheidung 22.10.2026, Raum orbit-prime-brisk-57DM).

Befund (Prod-Logs 17:00-19:42 UTC, nur Metadaten): jede per barge_in unterbrochene Agenten-Aussage
kam als "Noch kurz von vorhin: ..." zurück, 25x in 2,7 h, Spitze 7 in 20 Min. Nach dem Nachholen
wurde der Eintrag nur gelöscht; derselbe Inhalt (Rest neu, Agent sagt die Frage erneut) kam als
neuer Eintrag wieder rein und wurde wieder nachgeholt. Dazu sprachen Merkliste, Board-Leerlauf und
"noch dran" unabhängig voneinander: 8-12 automatische Äußerungen je 10 Min.

Geprüft wird:
  1. Ein nachgeholtes Element (seq oder Text) kommt nie wieder auf die Merkliste.
  2. "Noch kurz von vorhin" nie über einen Rest einer Nachholung.
  3. AutoVoice (seit 23.10.): nur Inhalt, dieselbe Info nie zweimal, keine Zeit-/Anzahl-Limits.

  4. Kontext bleibt: gedrosselte Einträge bleiben auf der Merkliste (Deltas Kontext).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import lang as call_lang
from agent.conversation import AutoVoice, Merkliste
from agent.tests.test_status_takt import CL, _setup

LINE = "Der Login-Fix ist gemergt und wartet nur noch auf das Deployment am Abend."
LINE2 = "Die Rechnung für Oktober ist verschickt und liegt im Ordner Buchhaltung bereit."



@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    for k in ("VOICEHOOK_AUTO_SAY_GATE", "VOICEHOOK_AUTO_SAY_GAP_S", "VOICEHOOK_AUTO_SAY_REPEAT_S"):
        monkeypatch.delenv(k, raising=False)


class Clk:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# ── 1. Merkliste: einmal nachgeholt = erledigt ─────────────────────────────────────────
def test_recalled_text_never_comes_back() -> None:
    clk = Clk()
    m = Merkliste(clk)
    it = m.add(LINE, "operator", owner=CL)
    it.meta["seq"] = 60
    m.said(it.id)
    clk.t += 120
    assert m.add(LINE, "operator", owner=CL) is None                       # gleicher Text
    assert m.add(LINE[:-1] + " heute.", "operator", owner=CL) is None      # fast gleich
    assert m.add(LINE2, "operator", owner=CL) is not None                  # Positivkontrolle: Neues geht


def test_recalled_seq_never_comes_back() -> None:
    clk = Clk()
    m = Merkliste(clk)
    it = m.add(LINE, "operator", owner=CL)
    it.meta["seq"] = 60
    m.said(it.id)
    assert m.add(LINE2, "operator", owner=CL, seq=60) is None              # Rest derselben Aussage
    assert m.add(LINE2, "operator", owner=CL, seq=61) is not None


# ── 2. AutoVoice: nur Inhalt, keine Zeit (Produktentscheidung 23.10.) ───────────────────────────────
def test_autovoice_content_only_no_time_no_human_turn() -> None:
    g = AutoVoice(Clk())
    assert g.allow("a")[0]
    g.said("a")
    assert g.allow("b")[0]                          # sofort, ohne Abstand und Menschen-Turn
    g.said(LINE)
    assert g.allow(LINE) == (False, "wiederholung")  # dieselbe Info nie wieder, egal wann
    assert g.allow(LINE2)[0]


# ── 3. Relay: Wirkung im Call ───────────────────────────────────────────────────────────
def _recalls(session) -> list[str]:  # noqa: ANN001
    return [s for s in session.said if "Themenbezug" in s]


def _human_says(session, text: str = "Ja, mach weiter.") -> None:  # noqa: ANN001
    item = SimpleNamespace(role="user", text_content=text, interrupted=False)
    session.listeners["conversation_item_added"](SimpleNamespace(item=item))


@pytest.mark.asyncio
async def test_same_say_interrupted_again_is_not_recalled_twice(monkeypatch) -> None:  # noqa: ANN001
    """Vorfall seq=60: unterbrochen, nachgeholt, derselbe Inhalt kommt neu und wird wieder
    unterbrochen: nur das Erledigt-Gedächtnis entscheidet."""
    agent, session, h, clock = await _setup(mode=None)
    h.unsaid_note(LINE, "operator", CL, seq=60)
    clock.t += 30
    h.status_takt_tick()
    assert len(_recalls(session)) == 1
    session.handles[-1].finish()
    await asyncio.sleep(0)
    h.unsaid_note(LINE, "operator", CL, seq=72)    # derselbe Inhalt, neue seq
    h.unsaid_note(LINE2, "operator", CL, seq=60)   # Rest derselben seq
    clock.t += 15
    h.status_takt_tick()
    assert len(_recalls(session)) == 1


@pytest.mark.asyncio
async def test_two_recalls_no_gap_no_human_turn_needed() -> None:
    """Produktentscheidung 23.10.: kein Abstand, kein "nie zwei ohne Menschen-Satz"; neue Info kommt sofort."""
    agent, session, h, clock = await _setup(mode=None)
    h.unsaid_note(LINE, "operator", CL)
    clock.t += 30
    h.status_takt_tick()
    session.handles[-1].finish()
    await asyncio.sleep(0)
    h.unsaid_note(LINE2, "operator", CL)
    clock.t += 5
    h.status_takt_tick()
    assert len(_recalls(session)) == 2
    assert LINE2 in _recalls(session)[-1]
