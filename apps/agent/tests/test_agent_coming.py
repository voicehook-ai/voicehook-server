"""Agent-Call (MCP create_call): Delta sagt einmal "Dein Agent kommt gleich dazu", solange
nach dem Öffnen noch kein Operator im Raum ist (Befund 09.10. prime-cobalt-spark-WTWN)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from agent import lang
from agent import worker as w


class _Room:
    def __init__(self, metadata: str = "", parts=()):
        self.metadata = metadata
        self.remote_participants = {p.identity: p for p in parts}
        self.handlers: dict[str, list] = {}

    def on(self, ev, cb):
        self.handlers.setdefault(ev, []).append(cb)

    def emit(self, ev, *a):
        for cb in self.handlers.get(ev, []):
            cb(*a)


class _Session:
    def __init__(self):
        self.said: list[str] = []

    def say(self, text, allow_interruptions=True):
        self.said.append(text)


def _p(identity: str, *, op: bool = False):
    return SimpleNamespace(identity=identity, kind=0, attributes={"vh.role": "agent"} if op else {},
                           name=identity)


AC = json.dumps({"vh.ac": 1})


def test_says_once_when_human_is_there_and_no_operator():
    room, s = _Room(AC, [_p("gast-abcd")]), _Session()
    w.wire_agent_coming(s, room, live=False)
    room.emit("participant_connected", _p("gast-zwei"))
    assert s.said == [w.AGENT_COMING_DE] == ["Dein Agent kommt gleich dazu."]


def test_waits_for_the_human_then_says_once():
    room, s = _Room(AC), _Session()
    w.wire_agent_coming(s, room, live=False)
    assert s.said == []
    h = _p("gast-abcd")
    room.remote_participants[h.identity] = h
    room.emit("participant_connected", h)
    room.emit("participant_connected", h)
    assert s.said == [w.AGENT_COMING_DE]


def test_english_room():
    lang.set_current("en")
    room, s = _Room(json.dumps({"vh.lang": "en", "vh.ac": 1}), [_p("guest-abcd")]), _Session()
    w.wire_agent_coming(s, room, live=False)
    assert s.said == ["Your agent is joining in a moment."]


def test_silent_when_operator_already_there_or_not_an_agent_call():
    room, s = _Room(AC, [_p("gast-abcd"), _p("claude-bridge-1", op=True)]), _Session()
    w.wire_agent_coming(s, room, live=False)
    plain, s2 = _Room("", [_p("gast-abcd")]), _Session()
    w.wire_agent_coming(s2, plain, live=False)
    assert s.said == [] and s2.said == []
    assert not w.is_agent_call_room(_Room("kaputt{"))
