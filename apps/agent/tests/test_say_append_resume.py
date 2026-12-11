"""Operator-say: Reihenfolge und Nachholen (Inhaber, Live 20.10.2026).

1. mode=append reiht sich hinter die laufende Äußerung ein, auch hinter Deltas eigene
   Antworten, Takt- und Stream-Ansagen; nie schneiden. Nur priority urgent unterbricht.
2. Abgebrochene says werden ab dem SATZANFANG des abgebrochenen Satzes nachgeholt, nie als
   Fragment ab der Schnittstelle ("ihre offenen Einträge ... um, ...").
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import lang as call_lang
from agent.relay import resume_rest
from agent.tests.test_status_takt import CL, _board, _pkt, _setup, _updates, say_instruction

INHABER = ("Alle Sessions formulieren ihre offenen Einträge und Entscheidungen jetzt in ganzen "
          "Sätzen um, mit Produkt, was und wozu.")


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


def _state(session, new: str) -> None:  # noqa: ANN001
    session.agent_state = new
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="x", new_state=new))


# ── 1. append schneidet nie ─────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_append_waits_behind_running_takt_update() -> None:
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    h.status_takt_tick()
    upd = session.handles[-1]
    assert upd.instructions == say_instruction("doing", "baut den Login-Fix", "Claude")
    await h.on_say(_pkt({"text": "Kurze Frage an dich.", "seq": 3}))
    await asyncio.sleep(0.05)
    assert not upd.done()                                # Deltas Ansage läuft weiter
    assert session.said[-1] != "Kurze Frage an dich."    # say wartet dahinter
    upd.finish()
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Kurze Frage an dich."    # danach als Nächstes


@pytest.mark.asyncio
async def test_append_waits_behind_delta_own_reply() -> None:
    agent, session, h, clock = await _setup(mode=None)
    own = session.generate_reply(user_input="Deltas eigene Erklärung")   # LLM-Antwort
    session.current_speech = own
    _state(session, "speaking")
    await h.on_say(_pkt({"text": "Der Build ist durch.", "seq": 4}))
    await asyncio.sleep(0.05)
    assert not own.done() and not session.interrupt.called
    assert "Der Build ist durch." not in session.said
    own.finish()
    session.current_speech = None
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Der Build ist durch."


@pytest.mark.asyncio
async def test_urgent_cuts_running_takt_update() -> None:   # Positivkontrolle
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    h.status_takt_tick()
    upd = session.handles[-1]
    assert _updates(session)
    await h.on_say(_pkt({"text": "Korrektur: falscher Branch.", "seq": 5, "priority": "urgent"}))
    await asyncio.sleep(0.05)
    assert upd.done() and upd.interrupted
    assert session.said[-1] == "Korrektur: falscher Branch."


@pytest.mark.asyncio
async def test_urgent_cuts_delta_own_reply() -> None:       # Positivkontrolle
    agent, session, h, clock = await _setup(mode=None)
    own = session.generate_reply(user_input="Deltas eigene Erklärung")
    session.current_speech = own
    _state(session, "speaking")
    await h.on_say(_pkt({"text": "Stopp, das stimmt nicht.", "seq": 6, "priority": "urgent"}))
    await asyncio.sleep(0.05)
    assert session.interrupt.called
    assert session.said[-1] == "Stopp, das stimmt nicht."


# ── 2. Nachholen ab Satzanfang ──────────────────────────────────────────────────────────
@pytest.mark.parametrize(("full", "spoken", "want"), [
    (INHABER, "Alle Sessions formulieren", INHABER),
    ("Der Fix ist gebaut. " + INHABER, "Der Fix ist gebaut. Alle Sessions formulieren", INHABER),
    ("Der Fix ist gebaut. Der PR wartet auf dich.", "Der Fix ist gebaut.", "Der PR wartet auf dich."),
    ("Eins. Zwei.", "Eins. Zwei.", ""),
    (INHABER, "", INHABER),
    ("Das ist z. B. ein Test hier.", "Das ist z. B. ein", "Das ist z. B. ein Test hier."),
    ("Fertig in ca. zehn Minuten. Am 20. Oktober live.", "Fertig in ca. zehn Minuten. Am 20.",
     "Am 20. Oktober live."),
])
def test_resume_rest_starts_at_sentence(full: str, spoken: str, want: str) -> None:
    assert resume_rest(full, spoken) == want


@pytest.mark.asyncio
async def test_recall_after_barge_in_starts_at_sentence() -> None:
    agent, session, h, clock = await _setup(mode=None)
    await h.on_say(SimpleNamespace(data=json.dumps({"text": INHABER}).encode(),
                                   participant=SimpleNamespace(identity=CL)))
    await asyncio.sleep(0.05)
    assert session.said[-1] == INHABER
    h.on_user_transcript(SimpleNamespace(transcript="Moment, warte mal kurz", is_final=True, speaker_id=None))
    session.handles[-1].finish("Alle Sessions formulieren", interrupted=True)
    await asyncio.sleep(0.05)
    clock.t += 30
    h.status_takt_tick()
    assert (INHABER in session.said[-1] and "Themenbezug" in session.said[-1])


@pytest.mark.asyncio
async def test_requeued_rest_after_false_barge_starts_at_sentence() -> None:
    agent, session, h, clock = await _setup(mode=None)
    text = "Der Fix ist gebaut. " + INHABER
    await h.on_say(_pkt({"text": text, "seq": 7}))
    await asyncio.sleep(0.05)
    session.handles[-1].finish("Der Fix ist gebaut. Alle Sessions formulieren", interrupted=True)
    await asyncio.sleep(0.05)                            # ohne Nutzersprache: Rest neu
    assert session.said[-1] == INHABER
