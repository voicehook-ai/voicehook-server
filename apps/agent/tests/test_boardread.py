"""Delta liest das Board vor (boardread.py, Produktentscheidung 20.10.2026, Call flux-ember-tide-NETK).

Repro (rot auf main): Board-Nachfrage bei aktivem Operator -> Delta-Gate "Operator aktiv
(say_vor_7s)", nur Wartesatz; im Leerlauf in Stufe "Auf Nachfrage" liest Delta nie etwas vor.
Positivkontrollen: Aufträge und sonstige Turns bleiben beim Gate, Stufe "Aus" bleibt still,
nie während der Mensch spricht, nie bei Ton aus, nie zweimal derselbe Eintrag."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import solo
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_status_takt import Clock, TaktSession

BOARD_QS = [
    "Delta könnte die Sachen auf dem Live-Board vorlesen, warum macht er das nicht?",
    "Was steht auf dem Board?",
    "Lies mal vor, was offen ist",
    "Was ist noch offen?",
    "Was macht Claude Code?",
    "What's on the board?",
    "Can you read the entries out?",
    "Kannst du die offenen Punkte vorlesen?",
    "Was steht an?",
]


def _items(text: str) -> list:
    return [SimpleNamespace(type="message", role="user", text_content=text)]


@pytest.mark.parametrize("text", BOARD_QS)
def test_board_question_bypasses_operator_gate(text: str) -> None:
    agent = RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_vor_7s"
    assert agent._operator_gate(_items(text)) is None


@pytest.mark.parametrize("text", ["Wann ist der Deploy fertig", "Bau das Board neu",
                                  "Schreib die Mail an Samuel", "ok danke",
                                  # Fragen an den Agenten, kein Board-Inhalt (Review 20.10.)
                                  # Vorlese-Bitten ("Lies mir die Mail vor") beantwortet Delta seit
                                  # #570 selbst aus seinem Kontext (asks_readout), darum nicht hier
                                  "Was ist da kaputt?", "Was steht in der Mail von Samuel?",
                                  "Was ist denn da passiert?", "What is open source?"])
def test_other_turns_keep_operator_gate(text: str) -> None:   # Positivkontrolle
    agent = RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_vor_7s"
    assert agent._operator_gate(_items(text)) == "say_vor_7s"


def test_board_question_gets_own_answer_not_only_wait_line(monkeypatch) -> None:
    """Board-Frage bei aktivem Operator: Delta antwortet sofort selbst aus dem Board (LLM-Turn).
    Seit 22.10. (Inhaber: Delta antwortet auf jeden Turn) antwortet er auch auf andere Turns,
    wartet dort aber, bis der Operator nicht mehr spricht."""
    from livekit.agents import Agent

    async def fake_llm(self, ctx, tools, settings):  # noqa: ANN001, ANN202
        yield "Offen ist noch der Login-Fix, er wartet auf deine Freigabe."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm)

    async def run(text: str) -> str:
        agent = RelayAgent(instructions="x", speakers=None)
        busy = iter(["say_spricht", "say_spricht"])
        agent.operator_active = lambda: next(busy, None)   # Operator spricht kurz, dann fertig
        out = []
        async for chunk in agent.llm_node(SimpleNamespace(items=_items(text), copy=lambda: SimpleNamespace(items=[])),
                                          [], None):
            out.append(chunk if isinstance(chunk, str) else str(getattr(chunk, "delta", chunk)))
        return "".join(out)

    assert "Login-Fix" in asyncio.run(run("Was ist noch offen?"))
    assert "Login-Fix" in asyncio.run(run("Wann ist der Deploy fertig"))   # auf main: still


# ----- Leerlauf ------------------------------------------------------------------------
OPS = [("claude-1", "Claude")]


def _pkt(who: str, payload: dict):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(), participant=SimpleNamespace(identity=who, attributes={}))


async def _setup(stage: str, *, solo_on: bool):  # noqa: ANN202
    solo.set_current(solo_on)
    solo.set_present(solo_on)
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {i: SimpleNamespace(identity=i, name="", attributes={"vh.role": "agent", "vh.name": lab})
                                for i, lab in OPS}
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock, status_interval_s=0.0)
    await h.on_agent_presence(True, "Claude", operators=["claude-1"])
    await h.on_takt(_pkt("user-x", {"stage": stage}))
    for hd in session.handles:
        hd.finish()
    await h.on_status(_pkt("claude-1", {
        "doing": "baue den Login-Fix",
        "open": ["PR 540 wartet auf Freigabe"],
        "done": [],
        "meta": {"open": [{"context": "Der Fix behebt den Redirect nach dem Login, Tests sind grün."}]},
    }))
    h.status_takt_tick()
    return session, h, clock


def _reads(session) -> list[str]:  # noqa: ANN001
    return [h.instructions for h in session.replies if "vom Board" in (h.instructions or "")]


def _finish(session) -> None:  # noqa: ANN001
    for hd in session.handles:
        hd.finish()


@pytest.mark.parametrize("solo_on", [False, True])
def test_idle_reads_one_new_entry_with_context_never_twice(solo_on: bool) -> None:
    async def go():
        session, h, clock = await _setup("ask", solo_on=solo_on)
        clock.t += 10
        h.status_takt_tick()
        early = list(_reads(session))                 # 10 s still: echte Pause, sofort (kein 25-s-Warten)
        clock.t += 20
        h.status_takt_tick()
        first = list(_reads(session))
        _finish(session)
        clock.t += 30
        h.status_takt_tick()
        gated = list(_reads(session))                 # 23.10.: nächste neue Info sofort, ohne Menschen-Turn
        session.listeners["conversation_item_added"](SimpleNamespace(
            item=SimpleNamespace(role="user", text_content="Okay.", interrupted=False)))
        clock.t += 40
        h.status_takt_tick()
        second = list(_reads(session))
        _finish(session)
        clock.t += 60
        h.status_takt_tick()                          # nichts Neues: still
        return early, first, gated, second, list(_reads(session))

    early, first, gated, second, third = asyncio.run(go())
    solo.set_current(False)
    solo.set_present(False)
    assert len(early) == 1 and "Login-Fix" in early[0]
    assert first == early                              # spricht noch: nicht ins Wort fallen
    assert len(gated) == 2 and "PR 540" in gated[1] and "Redirect nach dem Login" in gated[1]
    assert "Login-Fix" not in gated[1]                 # nie Wiederholung
    assert second == gated and third == gated          # nichts Neues: still


@pytest.mark.parametrize("solo_on", [False, True])
def test_idle_read_silent_when_off_user_speaks_or_speaker_muted(solo_on: bool) -> None:
    async def off():
        session, h, clock = await _setup("off", solo_on=solo_on)   # Stufe Aus: nie von sich aus
        clock.t += 60
        h.status_takt_tick()
        return _reads(session)

    async def speaking():
        session, h, clock = await _setup("ask", solo_on=solo_on)
        clock.t += 60
        session.user_state = "speaking"
        h.status_takt_tick()
        return _reads(session)

    async def muted():
        session, h, clock = await _setup("ask", solo_on=solo_on)
        h.on_human_state({"speaker_muted": True})
        clock.t += 60
        h.status_takt_tick()
        return _reads(session)

    try:
        assert asyncio.run(off()) == []
        assert asyncio.run(speaking()) == []
        assert asyncio.run(muted()) == []
    finally:
        solo.set_current(False)
        solo.set_present(False)


def test_loop_filter_keeps_real_board_content() -> None:
    """#536 filterte jede Zeile mit "warte auf"/"wait for"/"poll": echte Inhalte ("wartet auf
    deine Freigabe") fielen aus Helfer-Board und Feed für Delta. Nur die Schleife selbst fällt weg."""
    from agent.activity import speakable

    for s in ("Warte auf Inhabers Freigabe für PR 540", "Waiting for review on PR 540",
              "Polling-Fix für den Kalender gebaut"):
        assert speakable(s) == s, s
    for s in ("Read call event", "Wait for next call event", "Warte auf das nächste Ereignis",  # Positivkontrolle
              "Listening for the next event", "Poll-Schleife läuft", "Zuhör-Schleife läuft",
              "Warte auf den nächsten Turn", "Polling", "Ich polle weiter"):
        assert speakable(s) is None, s
