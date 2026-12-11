"""Mehrere wartende says desselben Agenten werden im Knotenpunkt EINE Ansage (Produktentscheidung 07.12.,
lucid-flux-flux-J34G 16:09 bis 16:10 UTC: sieben kurze says in einer Sekunde, Delta formulierte jede
einzeln und sagte siebenmal fast denselben Satz. „Wie oft willst Du's noch wiederholen?“)."""

from __future__ import annotations

import json
import logging

import pytest

from agent import relay
from agent.relay import TOPIC_SAY_STATUS
from agent.tests.test_multi_operator import CL, DS, _build, _drain, _finish_all, _pkt

SAYS = ["Alles klar, wird ohne ständiges Nachfragen umgesetzt.", "Alles klar, wir machen das genau wie besprochen.",
        "Verstanden, wird genau so umgesetzt.", "Ich habe den Stand von 1086 Credits notiert.",
        "Wir setzen die Punkte wie besprochen um.", "Die übrigen Punkte folgen danach.",
        "Der Stand ist notiert."]


def _status(room) -> list[dict]:  # noqa: ANN001
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == TOPIC_SAY_STATUS:
            out.append(json.loads(c.kwargs["payload"].decode()))
    return out


def _hub(monkeypatch, on=True):  # noqa: ANN001, ANN202
    from agent import v5mode

    if on:
        monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    else:
        monkeypatch.delenv(relay.ENV_DELTA_HUB, raising=False)
    session, agent, room, h = _build()
    instr: list[str] = []

    def gen(instructions="", allow_interruptions=True, **k):  # noqa: ANN001, ANN003, ANN202
        instr.append(instructions)
        return session.say("<delta>", allow_interruptions=allow_interruptions)

    session.generate_reply = gen
    v5mode.set_active(False)
    return session, agent, room, h, instr


@pytest.mark.asyncio
async def test_sieben_wartende_says_werden_eine_ansage(monkeypatch, caplog):
    session, _agent, room, h, instr = _hub(monkeypatch)
    session.delta("speaking")                            # Delta spricht gerade: alle sieben warten
    for i, t in enumerate(SAYS, 1):
        await h.on_say(_pkt(CL, {"text": t, "seq": i}))
    await _drain()
    assert instr == []
    with caplog.at_level(logging.INFO, logger=relay.logger.name):
        session.delta("listening")                       # Delta fertig: die Warteschlange läuft an
        await _finish_all(session)
    assert len(instr) == 1, instr                        # Delta formuliert genau einmal
    for t in SAYS:                                       # und bekommt alle sieben Texte, in Reihenfolge
        assert t in instr[0]
    assert [instr[0].index(t) for t in SAYS] == sorted(instr[0].index(t) for t in SAYS)
    st = _status(room)
    bundled = [d for d in st if d["state"] == "covered"]
    assert [d["seq"] for d in bundled] == [2, 3, 4, 5, 6, 7]
    assert all(d.get("reason") == "bundled" and d.get("bundled_into") == 1 for d in bundled)
    assert any(d["seq"] == 1 and d["state"] == "speaking" for d in st)
    assert not any(d["seq"] in (2, 3, 4, 5, 6, 7) and d["state"] in ("speaking", "spoken") for d in st)
    line = next(m for m in caplog.messages if m.startswith("[operator.say] gebündelt"))
    assert "seq=1 plus=6" in line and "Credits" not in line


@pytest.mark.asyncio
async def test_fremder_agent_urgent_und_woertliches_bleiben_einzeln(monkeypatch):
    session, _agent, room, h, instr = _hub(monkeypatch)
    session.delta("speaking")
    await h.on_say(_pkt(CL, {"text": "Erster Punkt von Claude.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "Zweiter Punkt von Claude.", "seq": 2}))
    await h.on_say(_pkt(DS, {"text": "Punkt von DeepSeek.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "Dritter Punkt von Claude.", "seq": 3}))
    await _drain()
    session.delta("listening")
    await _finish_all(session)
    assert len(instr) == 3                               # Claude 1+2, DeepSeek, Claude 3: Reihenfolge bleibt
    assert "Erster Punkt" in instr[0] and "Zweiter Punkt" in instr[0] and "Dritter" not in instr[0]
    assert "DeepSeek" in instr[1] and "Dritter Punkt" in instr[2]
    cov = [(d["seq"], d.get("bundled_into")) for d in _status(room) if d["state"] == "covered"]
    assert cov == [(2, 1)]


@pytest.mark.asyncio
async def test_obergrenze_der_rest_bleibt_eigene_ansage(monkeypatch):
    monkeypatch.setattr(relay, "SAY_BUNDLE_MAX", 60)
    session, _agent, room, h, instr = _hub(monkeypatch)
    session.delta("speaking")
    for i, t in enumerate(["Punkt eins ist erledigt.", "Punkt zwei ist erledigt.", "Punkt drei ist erledigt."], 1):
        await h.on_say(_pkt(CL, {"text": t, "seq": i}))
    await _drain()
    session.delta("listening")
    await _finish_all(session)
    assert len(instr) == 2 and "Punkt zwei" in instr[0] and "Punkt drei" in instr[1]   # nichts geht verloren
    assert [d["seq"] for d in _status(room) if d["state"] == "covered"] == [2]


@pytest.mark.asyncio
async def test_ohne_knotenpunkt_bleibt_jede_say_einzeln_wie_bisher(monkeypatch):
    session, _agent, room, h, instr = _hub(monkeypatch, on=False)
    session.delta("speaking")
    for i, t in enumerate(SAYS[:3], 1):
        await h.on_say(_pkt(CL, {"text": t, "seq": i}))
    await _drain()
    session.delta("listening")
    await _finish_all(session)
    assert instr == [] and session.said == SAYS[:3]
    assert not any(d["state"] == "covered" for d in _status(room))
