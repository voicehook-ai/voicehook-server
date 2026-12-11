"""Live-Begrüßung (Produktentscheidung 10.10.): einmal je Call ein kurzer Gruß in der Call-Sprache, ca. 1 s
nach dem Verbinden des Menschen; nicht im Agent-Call-Raum, nicht mit Operator, nicht wenn
schon jemand spricht, nicht nach einem Neustart in einen laufenden Call, nie im Normal-Modus."""

from __future__ import annotations

import asyncio
import datetime
import json
from types import SimpleNamespace

import pytest

from agent import lang
from agent import worker as w
from agent.live import live_notice_user_input


class _Room:
    def __init__(self, metadata: str = "", parts=(), age_s: float = 2.0):
        self.metadata = metadata
        self.remote_participants = {p.identity: p for p in parts}
        self.handlers: dict[str, list] = {}
        self.creation_time = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age_s)

    def on(self, ev, cb):
        self.handlers.setdefault(ev, []).append(cb)

    def emit(self, ev, *a):
        for cb in self.handlers.get(ev, []):
            cb(*a)

    def add(self, p):
        self.remote_participants[p.identity] = p
        self.emit("participant_connected", p)


class _Session:
    def __init__(self):
        self.replies: list[str] = []
        self.said: list[str] = []
        self.user_state = "listening"
        self.agent_state = "listening"

    def generate_reply(self, user_input: str = "", allow_interruptions: bool = True):
        self.replies.append(user_input)

    def say(self, text, allow_interruptions=True):
        self.said.append(text)


def _p(identity: str, *, op: bool = False):
    return SimpleNamespace(identity=identity, kind=0, attributes={"vh.role": "agent"} if op else {},
                           name=identity)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(w, "GREETING_DELAY_S", 0.05)
    lang.set_current("de")
    yield
    lang.set_current("de")


async def _settle():
    await asyncio.sleep(0.15)


async def test_greets_once_after_human_connects_de():
    room, s = _Room(), _Session()
    w.wire_greeting(s, room, live=True)
    await _settle()
    assert s.replies == []                                # noch kein Mensch
    room.add(_p("gast-abcd"))
    room.add(_p("gast-zwei"))
    await _settle()
    assert s.replies == [live_notice_user_input("Hallo, ich bin Delta. Wie kann ich helfen?")]
    assert s.replies[0].startswith("[System] Systemansage") and "Sag jetzt wörtlich" not in s.replies[0]
    room.add(_p("gast-drei"))
    await _settle()
    assert len(s.replies) == 1                            # nur einmal je Call


async def test_greets_in_english():
    lang.set_current("en")
    room, s = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s, room, live=True)
    await _settle()
    assert s.replies == [live_notice_user_input("Hi, I'm Delta. How can I help?")]
    assert s.replies[0].startswith("[System] System notice") and s.replies[0].endswith("«Hi, I'm Delta. How can I help?»")


@pytest.mark.parametrize("case", ["agent_call", "operator", "user_speaking", "agent_speaking", "old_room", "review"])
async def test_no_greeting(case):
    meta = json.dumps({"vh.ac": 1}) if case == "agent_call" else ""
    parts = [_p("gast-abcd")] + ([_p("claude-bridge-1", op=True)] if case == "operator" else [])
    room, s = _Room(meta, parts, age_s=120 if case == "old_room" else 2), _Session()
    if case == "user_speaking":
        s.user_state = "speaking"
    if case == "agent_speaking":
        s.agent_state = "speaking"
    w.wire_greeting(s, room, live=False, review=case == "review")
    await _settle()
    assert s.replies == [] and s.said == []


async def test_operator_joining_during_the_delay_cancels_it():
    room, s = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s, room, live=True)
    room.add(_p("claude-bridge-1", op=True))
    await _settle()
    assert s.replies == []


async def test_normal_mode_greets_once_with_add_your_ai_de_en():
    room, s = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s, room, live=False)
    await _settle()
    room.add(_p("gast-zwei"))
    await _settle()
    assert s.said == ["Hallo, ich bin Delta. Füg deine KI hinzu, dann kann ich dir helfen."] and s.replies == []
    lang.set_current("en")
    room2, s2 = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s2, room2, live=False)
    await _settle()
    assert s2.said == ["Hi, I'm Delta. Add your AI and I can help you."]


async def test_normal_operator_in_first_second_cancels():
    room, s = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s, room, live=False)
    room.add(_p("claude-bridge-1", op=True))
    await _settle()
    assert s.said == [] and s.replies == []


@pytest.mark.parametrize("live", [False, True])
async def test_agent_listed_by_livekit_but_not_yet_seen_no_greeting(monkeypatch, live):
    """Live-Test 10.10.: der Agent trat 0,7 s nach dem Menschen bei, der Worker sah ihn erst
    nach 2,7 s; die LiveKit-Teilnehmerliste kennt ihn sofort -> kein Gruß."""
    monkeypatch.setattr(w, "_operator_listed", lambda room: True)
    room, s = _Room(parts=[_p("gast-abcd")]), _Session()
    w.wire_greeting(s, room, live=live)
    await _settle()
    assert s.said == [] and s.replies == []
