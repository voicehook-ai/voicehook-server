"""Doppelte Router-Frage (Produktentscheidung 29.10.2026, Call flux-onyx-bold-FEUA, 12:03 UTC).

Router-say seq 23 stand 11 s in "queued" (Inhaber sprach), lief ab 12:03:40, say_status meldete
aber bis "spoken" nur "queued" (kein "speaking"). Der Router hielt sie für hängend und schickte
seq 24 mit mode overwrite. overwrite ersetzte nur noch nicht Begonnenes, seq 23 lief schon ->
seq 24 kam danach zusätzlich: dieselbe Frage zweimal. Delta wusste danach nicht, welche Frage
doppelt kam ([ctx-parts] router=99): die gesprochenen Router-Sätze fehlten in seinem Kontext.

Fix (relay.py):
1. say_status "speaking" (seq, owner) beim echten Sprechbeginn; [operator.say]-Log mit Modus.
2. overwrite/revise während eine say DESSELBEN Besitzers spricht: inhaltlich abgedeckt ->
   neue verworfen (dropped, reason already_speaking_same); sonst endet die laufende am nächsten
   Satzende (ohne Satzende sofort) mit interrupted (reason superseded), die neue folgt.
   append unverändert.
3. Delta bekommt die zuletzt gesprochenen Operator-Sätze (Sprecher, Uhrzeit, Wortlaut gekürzt,
   SPOKEN_OPS_MAX_CHARS) als Block hinten im Kontext.

Positivkontrolle: auf origin/main (d97af7a) rot: doppelt gesprochen, kein "speaking", kein Block.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import pytest
from livekit.agents import Agent, llm

from agent import relay as relay_mod
from agent.relay import TOPIC_SAY_STATUS, RelayAgent
from agent.tests.test_multi_operator import CL, DS, QUIET, _build, _drain, _finish_all, _pkt, _pub

Q = "Soll ich den Pull Request für die Ring-Animation jetzt mergen?"
Q2 = "Darf die Ring-Animation danach gleich live, oder erst morgen früh?"


def _states(room, seq) -> list[tuple[str, str | None]]:  # noqa: ANN001
    return [(p["state"], p.get("reason")) for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["seq"] == seq]


# ----- 1. speaking-Status ----------------------------------------------------------------- #
async def test_speaking_status_when_say_starts():
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 23}))
    await _drain()
    assert session.said == [Q]                               # Positivkontrolle: läuft
    st = _states(room, 23)
    assert ("queued", None) in st and ("speaking", None) in st
    sp = next(p for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["state"] == "speaking")
    assert sp["owner"] == CL and sp["spoken_chars"] == 0
    await _finish_all(session)
    st = _states(room, 23)
    assert st.index(("speaking", None)) < st.index(("spoken", None))


async def test_speaking_not_sent_while_waiting():
    session, _a, room, h = _build()
    session.user("speaking")                                  # Nutzer redet: say wartet
    await h.on_say(_pkt(CL, {"text": Q, "seq": 23}))
    await asyncio.sleep(QUIET * 2)
    assert session.said == [] and ("speaking", None) not in _states(room, 23)
    session.user("listening")
    await asyncio.sleep(QUIET * 3)
    assert ("speaking", None) in _states(room, 23)


async def test_say_log_has_mode(caplog):
    _s, _a, _r, h = _build()
    with caplog.at_level(logging.INFO, logger="voicehook.relay"):
        await h.on_say(_pkt(CL, {"text": Q, "seq": 23, "mode": "overwrite"}))
        await _drain()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[operator.say] seq=")]
    assert lines and "mode=overwrite" in lines[0] and "Ring" not in lines[0]


# ----- 2. overwrite während eigene say spricht -------------------------------------------- #
async def test_overwrite_same_content_while_speaking_is_spoken_once():
    """Der Vorfall: seq 23 läuft, seq 24 (overwrite, gleiche Frage) -> heute doppelt."""
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 23}))
    await _drain()
    assert session.said == [Q]
    await h.on_say(_pkt(CL, {"text": "Soll ich den Pull Request zur Ring-Animation jetzt mergen?",
                             "seq": 24, "mode": "overwrite"}))
    await _drain()
    assert not session.handles[0].done()                      # die laufende spricht weiter
    await _finish_all(session)
    assert session.said == [Q]                                # einmal, nicht doppelt
    assert ("dropped", "already_speaking_same") in _states(room, 24)
    assert ("spoken", None) in _states(room, 23)


async def test_revise_same_content_while_speaking_dropped_too():
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 1}))
    await _drain()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 2, "mode": "revise"}))
    await _finish_all(session)
    assert session.said == [Q]
    assert ("dropped", "already_speaking_same") in _states(room, 2)


async def test_overwrite_new_content_cuts_running_without_sentence_end():
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "Ich prüfe gerade den Build und die Tests auf devbox", "seq": 1}))
    await _drain()
    session.handles[0].cut_at = "Ich prüfe gerade"
    await h.on_say(_pkt(CL, {"text": "Neu: der Deploy ist live, bitte jetzt testen.", "seq": 2,
                             "mode": "overwrite"}))
    await _drain()
    assert session.handles[0].interrupted                     # sofort beendet (kein Satzende)
    await _finish_all(session)
    assert session.said == ["Ich prüfe gerade den Build und die Tests auf devbox",
                            "Neu: der Deploy ist live, bitte jetzt testen."]
    st = [p for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["seq"] == 1 and p["state"] == "interrupted"]
    assert st and st[0]["reason"] == "superseded" and st[0]["spoken_chars"] == len("Ich prüfe gerade")
    assert ("spoken", None) in _states(room, 2)
    assert ("requeued", None) not in _states(room, 1)        # Rest kommt nicht wieder (VH-R1)


async def test_overwrite_new_content_waits_for_sentence_end(monkeypatch):
    monkeypatch.setattr(relay_mod, "SAY_CHARS_PER_S", 100.0)   # Satzende nach ~0,2 s
    session, _a, room, h = _build()
    first = "Der erste Satz ist gleich vorbei. Dann kommt noch ein zweiter, langer Satz mit Details."
    await h.on_say(_pkt(CL, {"text": first, "seq": 1}))
    await _drain()
    session.handles[0].cut_at = "Der erste Satz ist gleich vorbei."
    await h.on_say(_pkt(CL, {"text": "Ganz anders: bitte den Server neu starten.", "seq": 2,
                             "mode": "overwrite"}))
    await _drain()
    assert not session.handles[0].done()                      # nicht mitten im Satz
    await asyncio.sleep(0.5)
    assert session.handles[0].interrupted                     # am Satzende beendet
    await _finish_all(session)
    assert session.said[-1] == "Ganz anders: bitte den Server neu starten."
    st = [p for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["seq"] == 1 and p["state"] == "interrupted"]
    assert st and st[0]["reason"] == "superseded"


async def test_append_while_speaking_unchanged():
    """append (Default) reiht weiter an. Seit Produktentscheidung 09.11. („Du hast es jetzt siebenmal gesagt“,
    ember-orbit-pulse-BBJ6): denselben Inhalt desselben Agenten, der schon ganz gesprochen wurde,
    spricht Delta nicht noch einmal; die zweite bekommt covered, nie dropped."""
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 1}))
    await _drain()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 2}))
    await _finish_all(session)
    assert session.said == [Q]
    states = [s for s, _r in _states(room, 2)]
    assert "covered" in states and "dropped" not in states
    await h.on_say(_pkt(CL, {"text": "Die Ring-Animation ist jetzt in Staging, bitte einmal ansehen.", "seq": 3}))
    await _finish_all(session)
    assert len(session.said) == 2   # neuer Inhalt kommt weiter


async def test_overwrite_other_owner_running_untouched():
    """Positivkontrolle: fremde laufende say wird nie verworfen oder gekürzt."""
    session, _a, room, h = _build()
    await h.on_say(_pkt(DS, {"text": Q, "seq": 1}))
    await _drain()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 1, "mode": "overwrite"}))
    await _drain()
    assert not session.handles[0].done()
    await _finish_all(session)
    assert session.said == [Q, Q]


# ----- 3. Delta-Kontext: zuletzt gesprochene Operator-Sätze -------------------------------- #
def test_spoken_ops_block_bounded_and_labelled():
    agent = RelayAgent(instructions="x")
    agent.now = lambda: datetime(2026, 10, 29, 12, 3, 40, tzinfo=UTC)  # 13:03:40 Berlin
    for k in range(30):
        agent.note_operator_spoken("Router", f"Satz {k:02d} " + "mit Inhalt " * 10)
    block = relay_mod.spoken_ops_block(list(agent.spoken_ops))
    assert "Router" in block and "13:03:40" in block
    assert "Satz 29" in block and "Satz 00" not in block      # neueste bleiben
    body = block.split("\n", 1)[1]
    assert len(body) <= relay_mod.SPOKEN_OPS_MAX_CHARS
    assert relay_mod.spoken_ops_block([]) == ""


async def test_delta_context_has_spoken_router_sentences(monkeypatch):
    seen = {}

    async def fake_llm_node(_agent, c, _tools, _ms):
        seen["items"] = list(c.items)
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    session, agent, _room, h = _build()
    await h.on_say(_pkt(CL, {"text": Q, "seq": 23}))
    await _drain()
    await h.on_say(_pkt(CL, {"text": Q2, "seq": 24}))         # zweite, andere Frage zum selben Thema
    await _finish_all(session)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="Kern")
    ctx.add_message(role="user", content="Welche Frage kam doppelt?")
    [c async for c in agent.llm_node(ctx, [], None)]
    texts = [i.text_content for i in seen["items"] if getattr(i, "role", None) == "system"]
    block = next((t for t in texts if t and "Zuletzt gesprochen" in t), None)
    assert block is not None, texts
    assert block.count("Ring-Animation") == 2                 # beide Wiedergaben sichtbar
    assert seen["items"][-1].role == "user"                   # Block vor dem Nutzer-Turn


async def test_ctx_parts_counts_spoken_block(monkeypatch, caplog):
    async def fake_llm_node(_agent, c, _tools, _ms):
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    agent = RelayAgent(instructions="x")
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="Kern")
    ctx.add_message(role="user", content="Frage?")
    with caplog.at_level(logging.INFO, logger="voicehook.relay"):
        [c async for c in agent.llm_node(ctx, [], None)]
        agent.note_operator_spoken("Router", Q)
        [c async for c in agent.llm_node(ctx, [], None)]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[ctx-parts]")]
    before = dict(kv.split("=") for kv in lines[0].split()[1:-1])
    after = dict(kv.split("=") for kv in lines[-1].split()[1:-1])
    assert int(before["spoken"]) == 0 and int(after["spoken"]) > len(Q)
    assert "Ring" not in lines[-1]


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    from agent import lang as call_lang

    monkeypatch.setattr(call_lang, "_current", "de")
