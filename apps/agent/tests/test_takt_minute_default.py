"""Takt-Default 1 Minute, zusammengefasst (Produktentscheidung 19.10.2026, Live-Call: "Das sind zu viele
Updates. Delta bitte auf einmal pro Minute runterdrehen und zusammengefasst ... für die Zukunft
immer standardmäßig einmal pro Minute Update vorlesen").

Repro auf main: Solo-Streaming sprach in JEDER Pause (alle paar Sekunden eine Ansage), ohne
Solo galt Modus aus plus Takt-Frage, und im Minuten-Takt kam je Ansage nur EINE Zeile.
Hier: höchstens eine Ansage je Minute, eine Zusammenfassung von allem Neuen (Board, Activity
inkl. Helfer-Zeilen, offene Entscheidungen), direkte Antworten bleiben ungebremst.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from agent import solo
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers
from agent.statustakt import (
    DEFAULT_MODE,
    STAGES,
    TAKT_MARK2,
    StatusTakt,
    interval_s,
    join_every_mode,
    stage_of,
)


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _pkt(payload, ident="claude-1"):
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _handlers(clock):
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=clock, status_interval_s=0.0,
                             activity_interval=0.0)
    return session, agent, h


def _spoken(session) -> list[str]:
    return [c.kwargs.get("instructions", "") for c in session.generate_reply.call_args_list]


def _tick_for(h, clock, seconds: float, step: float = 1.0) -> None:
    end = clock.t + seconds
    while clock.t < end:
        clock.t += step
        h.status_takt_tick()


# ===== Default ===========================================================================
def test_default_is_one_minute_and_no_question():
    clock = _Clock()
    t = StatusTakt(clock)
    assert DEFAULT_MODE == "minute" and interval_s(t.mode) == 60.0
    assert t.stage() == "1min" and t.pull is True and t.user_set is False
    t.on_presence(True)
    t.on_operator_said("Hallo, hier ist Claude.")
    for _ in range(120):                       # zwei Minuten ohne Info: keine Frage, nichts
        clock.t += 1.0
        assert t.poll(pause=True, name="Claude") is None


def test_stages_and_mapping():
    assert STAGES == ("off", "ask", "30s", "1min", "2min", "5min", "live")
    t = StatusTakt(_Clock())
    for stage, mode in (("30s", "sec:30"), ("1min", "minute"), ("2min", "min:2"),
                        ("5min", "5min"), ("live", "ereignis"), ("off", "aus"), ("ask", "aus")):
        assert t.set_stage(stage) is True
        assert t.mode == mode and t.stage() == stage
    assert stage_of("min:10", True) is None     # Wert ohne Stufe (per Sprache): Extra-Pill


# ===== Normal (mehrere Agenten): eine Zusammenfassung je Minute ============================
def test_normal_many_events_one_summary_per_minute():
    async def go():
        solo.set_current(False)
        clock = _Clock()
        session, _agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        h.status_takt_tick()
        lines = []
        for i in range(4):
            clock.t += 5.0
            lines.append(f"12:0{i}:00 Edit: Schritt {i}")
            await h.on_activity(_pkt({"lines": list(lines)}))
            h.status_takt_tick()
        await h.on_status(_pkt({"doing": "Baut den Login um", "open": [], "done": ["Tests grün"]}))
        before = list(_spoken(session))
        _tick_for(h, clock, 45.0)                 # bis knapp über eine Minute
        first = list(_spoken(session))
        clock.t += 1.0
        lines.append("12:05:00 Edit: Schritt 9")
        await h.on_activity(_pkt({"lines": list(lines)}))
        _tick_for(h, clock, 30.0)                 # neue Zeile, aber erst 30 s seit der Ansage
        mid = list(_spoken(session))
        _tick_for(h, clock, 40.0)
        return before, first, mid, _spoken(session)

    before, first, mid, after = asyncio.run(go())
    assert before == []                           # vor Ablauf der Minute still
    assert len(first) == 1                        # EINE Ansage
    assert first[0].startswith(TAKT_MARK2)        # Zusammenfassung, höchstens zwei Sätze
    for s in ("Schritt 0", "Schritt 1", "Schritt 2", "Schritt 3", "Baut den Login um", "Tests grün"):
        assert s in first[0]
    assert len(mid) == 1                          # höchstens eine je Minute
    assert len(after) == 2 and "Schritt 9" in after[1] and "Schritt 0" not in after[1]


def test_normal_decision_in_summary():
    async def go():
        solo.set_current(False)
        clock = _Clock()
        session, _agent, h = _handlers(clock)
        h.set_decisions(lambda: [("d1", 1, "Soll ich deployen?", ["ja", "nein"])])
        await h.on_agent_presence(True, "Claude")
        clock.t += 1.0                            # erster Worker-Tick kurz nach dem Beitritt
        h.status_takt_tick()
        await h.on_activity(_pkt({"lines": ["12:00:00 Edit: Schritt A"]}))
        _tick_for(h, clock, 61.0)
        return _spoken(session)

    spoken = asyncio.run(go())
    # die Frage selbst nie in der Ansage, nur dass sie auf dem Board steht (Live-Bug 19.10. abends)
    assert len(spoken) == 1 and "Soll ich deployen?" not in spoken[0] and "Schritt A" in spoken[0]
    assert "Frage steht auf dem Board, nicht vorlesen" in spoken[0]


# ===== Solo (Default): Stream gebündelt, höchstens eine Ansage je Minute =================
def test_solo_stream_at_most_once_per_minute():
    async def go():
        solo.set_current(True)
        solo.set_present(False)
        clock = _Clock()
        session, _agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        h.status_takt_tick()
        lines = []
        counts = []
        for i in range(12):                       # alle 10 s eine neue Zeile, 2 Minuten lang
            lines.append(f"12:{i:02d}:00 Edit: Schritt {i}")
            await h.on_activity(_pkt({"lines": list(lines)}))
            _tick_for(h, clock, 10.0)
            counts.append(len(_spoken(session)))
        return counts, _spoken(session)

    try:
        counts, spoken = asyncio.run(go())
    finally:
        solo.set_current(False)
    assert counts[4] == 0                         # 50 s: noch keine Ansage
    assert len(spoken) == 2                       # 2 Minuten: genau zwei Ansagen
    assert all(f"Schritt {i}" in spoken[0] for i in range(5))


def test_solo_live_stage_keeps_streaming():
    async def go():
        solo.set_current(True)
        solo.set_present(False)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        assert agent.operator_status_takt("Nur wenn etwas passiert.") is True   # Laufend
        lines = []
        for i in range(3):
            lines.append(f"12:0{i}:00 Edit: Schritt {i}")
            await h.on_activity(_pkt({"lines": list(lines)}))
            _tick_for(h, clock, 10.0)
        return _spoken(session)

    try:
        spoken = asyncio.run(go())
    finally:
        solo.set_current(False)
    assert len(spoken) == 3                       # Laufend: wie bisher jede Pause


def test_direct_status_question_is_answered_immediately():
    async def go():
        solo.set_current(False)
        clock = _Clock()
        session, _agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        h.status_takt_tick()
        await h.on_say(_pkt({"text": "Ich baue gerade den Login um."}))
        return session.say.call_count + session.generate_reply.call_count

    assert asyncio.run(go()) >= 1                 # operator.say sofort, kein Takt dazwischen


# ===== Join-Parameter status_every ==========================================================
def test_join_every_mode():
    assert join_every_mode(60) == "minute"
    assert join_every_mode(30) == "sec:30"
    assert join_every_mode(120) == "min:2"
    assert join_every_mode(300) == "5min"
    assert join_every_mode(0) == "aus"
    for bad in (5, 61, 90, 7200, -1, True, "60", None):
        assert join_every_mode(bad) is None


def test_agent_default_applies_until_user_chooses():
    t = StatusTakt(_Clock())
    assert t.set_agent_every(300) is True and t.mode == "5min" and t.user_set is False
    assert t.set_agent_every(0) is True and t.mode == "aus" and t.pull is True   # wie Nur auf Frage
    t.set_stage("2min")
    assert t.set_agent_every(30) is False and t.mode == "min:2"                  # Mensch gewinnt


def test_mcp_join_has_status_every_and_context_fact():
    from agent import mcp_server

    tools = {t.name: t for t in asyncio.run(mcp_server.build().list_tools())}
    assert "status_every" in tools["join"].input_schema["properties"]
    assert "status_every" in mcp_server._CONTEXT_FACTS


def test_worker_reads_vh_status_every_once_per_operator():
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    assert '"vh.status_every"' in src and "takt_agent_every" in src


def test_relay_agent_every_sets_takt_then_ticks():
    async def go():
        solo.set_current(False)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        assert h.takt_agent_every(120) is True          # Vorgabe 2 Min
        clock.t += 1.0
        h.status_takt_tick()
        await h.on_activity(_pkt({"lines": ["12:00:00 Edit: Schritt A"]}))
        _tick_for(h, clock, 70.0)
        early = len(_spoken(session))
        _tick_for(h, clock, 55.0)
        after = len(_spoken(session))
        assert agent.operator_status_takt("Updates aus.") is True   # Mensch wählt: Vorrang
        assert h.takt_agent_every(30) is False
        return early, after

    assert asyncio.run(go()) == (0, 1)
