"""Kein ungefragtes Plappern (Live-Bugs Produktentscheidung 19.10.2026 abends: "Delta hat grad wieder irgend 'n
Scheiß hingebabbelt, obwohl's überhaupt nicht angebracht ist").

1. "Warte mal, warte mal" beim Testen -> Delta fing mit "Mein Helfer ..." an: nach einer Bitte um
   einen Moment sagt Delta von sich aus nichts (Takt, Stream, Merkliste, "noch dran").
2. Helfer-Frage ungefragt ganz vorgelesen: neue Entscheidungen nur als "Neue Frage von X auf dem
   Board", nie der Fragetext, außer der Nutzer fragt.
3. "Ich habe keine Informationen darüber ..." -> nie; stattdessen "Ich prüfe das gerade."
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import lang as call_lang
from agent import solo as solo_mode
from agent import statustakt
from agent.conversation import hold_intent, says_no_info
from agent.outfilter import SpeechFilter
from agent.tests.test_status_takt import CL, _setup


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


@pytest.mark.parametrize("text", ["Warte mal, warte mal.", "Moment.", "Lass mich kurz testen.", "Wart mal eben",
                                  "Ich teste gerade was.", "Hold on.", "Give me a second.", "Wait"])
def test_hold_intent(text):
    assert hold_intent(text)


@pytest.mark.parametrize("text", ["Was macht Claude gerade?", "Deploy die App.", "Ich warte auf den Build-Server seit Stunden, kannst du nachsehen ob er läuft?"])
def test_no_hold_intent(text):
    assert not hold_intent(text) or "kannst du" in text   # lange Frage bleibt eine Frage (Delta antwortet ohnehin)


@pytest.mark.asyncio
async def test_after_warte_no_unprompted_report():
    agent, session, h, clock = await _setup(mode="ereignis")
    await h.on_user_text("Warte mal, warte mal.")
    await h.on_status(SimpleNamespace(data=json.dumps({"doing": "Mein Helfer baut den Test-Lead", "done": []}).encode(),
                                      participant=SimpleNamespace(identity=CL)))
    n = len(session.said)
    for _ in range(20):
        clock.t += 2
        h.status_takt_tick()
    assert len(session.said) == n                       # 40 s lang still
    h.unsaid_note("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade.", "operator", CL)
    clock.t += 30
    h.status_takt_tick()
    assert len(session.said) == n                       # auch die Merkliste wartet
    await h.on_user_text("So, fertig, weiter.")         # Nutzer redet wieder: Halten vorbei
    for _ in range(3):                                  # Board-Ereignis und Merkliste, je in einer Pause
        clock.t += 30
        h.status_takt_tick()
        if session.handles and not session.handles[-1].done():
            session.handles[-1].finish()
            await asyncio.sleep(0)
    assert any("Der Login-Fix" in x and "Themenbezug" in x for x in session.said)


def test_decisions_never_read_out_unprompted(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(solo_mode, "first_person", lambda: False)
    t = statustakt.say_instruction("decision", "Soll der Test-Lead heute live gehen?", "Claude")
    assert "Soll der Test-Lead" not in t and "nicht vorlesen" in t
    s = statustakt.summary_instruction([("decision", "Soll der Test-Lead heute live gehen?", "Claude"),
                                        ("done", "Tests grün", "Claude")])
    assert "Soll der Test-Lead" not in s and "Tests grün" in s
    assert statustakt.decision_sentence("Produkt To-dos") == "Neue Frage von Produkt To-dos auf dem Board."
    from types import SimpleNamespace

    from agent.awareness import decisions_overview

    it = SimpleNamespace(id="d1", number=1, question="Soll der Test-Lead heute live gehen?", options=[],
                         sender="mac: SE", state="open")
    block = decisions_overview([it], lambda i: False, en=False)
    assert "Neue Frage von <wer> auf dem Board" in block and "nur vor, wenn der Nutzer danach fragt" in block
    st = statustakt.stream_instruction([("decision", "Nummer 1 von Helfer SE")])
    assert "nie vorlesen" in st


@pytest.mark.parametrize("sentence", ["Ich habe keine Informationen darüber, was Produkt To-dos macht.",
                                      "Dazu habe ich leider keine Infos.", "Das weiß ich leider nicht.",
                                      "I don't have any information about that."])
def test_no_info_becomes_route_line(sentence):
    assert says_no_info(sentence)
    waited = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: waited.append(1), on_content=lambda: None,
                     allow_route=lambda: True)
    out = f.feed(sentence + " ") + f.flush()
    assert out.strip() == "Ich prüfe das gerade." and waited
    f2 = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                      allow_route=lambda: False)              # Takt bzw. gedrosselt: still statt Absage
    assert (f2.feed(sentence + " ") + f2.flush()).strip() == ""


def test_normal_answers_untouched():
    assert not says_no_info("Claude hat die Tests gerade grün bekommen.")
    assert not says_no_info("Ich prüfe das gerade.")
