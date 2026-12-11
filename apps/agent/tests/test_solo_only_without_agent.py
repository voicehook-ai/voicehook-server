"""Solo (Produktentscheidung 18.10., Call): Delta meldet sich NUR dann selbst (eigene Stimme, Identität
Delta), wenn KEIN Agent im Call ist. Sobald ein Agent beigetreten ist, spricht alles,
auch Begrüßung und Startsatz, in der Ich-Form und mit der Stimme des Agenten."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import alive, board, core, lang, relay, solo, stalestand, statustakt
from agent import worker as w


@pytest.fixture(autouse=True)
def _reset():
    lang.set_current("de")
    solo.reset()
    yield
    solo.reset()
    lang.set_current("de")


class _Handle:
    def __init__(self):
        self.interrupted = False

    def done(self):
        return False

    def interrupt(self):
        self.interrupted = True


class _Session:
    def __init__(self):
        self.said: list[str] = []
        self.handles: list[_Handle] = []

    def say(self, text, allow_interruptions=True):
        self.said.append(text)
        h = _Handle()
        self.handles.append(h)
        return h


class _Room:
    def __init__(self, metadata: str = "", parts=()):
        self.metadata = metadata
        self.name = "r"
        self.remote_participants = {p.identity: p for p in parts}
        self.handlers: dict[str, list] = {}

    def on(self, ev, cb):
        self.handlers.setdefault(ev, []).append(cb)

    def join(self, p):
        self.remote_participants[p.identity] = p
        for cb in self.handlers.get("participant_connected", []):
            cb(p)


def _p(identity: str, *, op: bool = False):
    return SimpleNamespace(identity=identity, kind=0, attributes={"vh.role": "agent"} if op else {},
                           name=identity)


AC = json.dumps({"vh.ac": 1, "vh.solo": 1})


def _run(coro_fn):
    asyncio.run(coro_fn())


# ----- Ohne Agent: Delta als er selbst, mit Agent nie ---------------------------------

def test_agent_coming_in_solo_waits_and_stays_silent_when_agent_joins(monkeypatch):
    monkeypatch.setattr(w, "GREETING_DELAY_S", 0.05)
    monkeypatch.setattr(w, "_operator_listed", lambda room: False)
    solo.set_current(True)

    async def go():
        room, s = _Room(AC, [_p("gast-abcd")]), _Session()
        w.wire_agent_coming(s, room, live=False)
        assert s.said == []                       # nicht sofort, erst nach der Wartezeit
        room.join(_p("claude-bridge-1", op=True))  # Agent kommt in der Wartezeit
        await asyncio.sleep(0.15)
        assert s.said == []

    _run(go)


def test_agent_coming_in_solo_silent_when_agent_is_listed(monkeypatch):
    monkeypatch.setattr(w, "GREETING_DELAY_S", 0.0)
    monkeypatch.setattr(w, "_operator_listed", lambda room: True)  # beitretend, lokal noch unsichtbar
    solo.set_current(True)

    async def go():
        room, s = _Room(AC, [_p("gast-abcd")]), _Session()
        w.wire_agent_coming(s, room, live=False)
        await asyncio.sleep(0.05)
        room.join(_p("gast-zwei"))
        await asyncio.sleep(0.05)
        assert s.said == []

    _run(go)


def test_agent_coming_in_solo_without_agent_says_it_once_then_cut_on_join(monkeypatch):
    # Positivkontrolle: ohne Agent spricht Delta als er selbst; kommt der Agent, bricht es ab
    monkeypatch.setattr(w, "GREETING_DELAY_S", 0.0)
    monkeypatch.setattr(w, "_operator_listed", lambda room: False)
    solo.set_current(True)

    async def go():
        room, s = _Room(AC, [_p("gast-abcd")]), _Session()
        w.wire_agent_coming(s, room, live=False)
        await asyncio.sleep(0.05)
        room.join(_p("gast-zwei"))
        await asyncio.sleep(0.05)
        assert s.said == [w.AGENT_COMING_DE]
        assert s.handles[0].interrupted is False
        room.join(_p("claude-bridge-1", op=True))
        assert s.handles[0].interrupted is True

    _run(go)


def test_agent_coming_without_solo_unchanged_immediate_and_not_cut():
    room, s = _Room(json.dumps({"vh.ac": 1}), [_p("gast-abcd")]), _Session()
    w.wire_agent_coming(s, room, live=False)
    assert s.said == [w.AGENT_COMING_DE]          # ohne Solo sofort, wie bisher
    room.join(_p("claude-bridge-1", op=True))
    assert s.handles[0].interrupted is False


def test_greeting_in_solo_is_cut_when_agent_joins(monkeypatch):
    monkeypatch.setattr(w, "GREETING_DELAY_S", 0.0)
    monkeypatch.setattr(w, "_operator_listed", lambda room: False)
    solo.set_current(True)

    async def go():
        room, s = _Room("", [_p("gast-abcd")]), _Session()
        w.wire_greeting(s, room, live=False)
        await asyncio.sleep(0.05)
        assert s.said == [w.NORMAL_GREETING_DE] and "Delta" in s.said[0]
        room.join(_p("gast-zwei"))                  # Mensch: kein Abbruch
        assert s.handles[0].interrupted is False
        room.join(_p("claude-bridge-1", op=True))
        assert s.handles[0].interrupted is True

    _run(go)


def test_cut_only_in_solo_and_only_for_agents():
    room, h = _Room(), _Handle()
    w.solo_cut_on_agent(room, h)                    # ohne Solo: nichts verdrahtet
    room.join(_p("claude-bridge-1", op=True))
    assert h.interrupted is False
    solo.set_current(True)
    w.solo_cut_on_agent(room, None)                 # Live/kein Handle: kein Fehler
    w.solo_cut_on_agent(room, h)
    room.join(_p("gast-abcd"))
    assert h.interrupted is False
    room.join(_p("claude-bridge-2", op=True))
    assert h.interrupted is True


def test_speak_notice_returns_handle():
    s = _Session()
    assert relay.speak_notice(s, "x") is s.handles[0]


def test_join_announce_first_person_before_presence_is_synced():
    # Ansage gilt einem beigetretenen Agenten: Ich-Form, auch wenn set_present noch aussteht
    solo.set_current(True)
    assert solo.first_person() is False
    assert w.join_announce_text(["Claude"]) == "Ich bin jetzt im Call und höre zu."
    solo.reset()
    assert w.join_announce_text(["Claude"]) == "Claude ist jetzt im Call und hört zu."


# ----- Mit Agent: jeder feste Satz in Ich-Form, nie Delta, nie der Agent in 3. Person ----

def _agent_sentences(name: str) -> dict[str, str]:
    b = {"doing": "baue den Login", "open": [], "done": []}
    last = board.status_sentence(b, name)
    return {
        "join": w.join_announce_text([name]),
        "unreachable": alive.unreachable_sentence(name),
        "busy": alive.busy_sentence(name),
        "working": alive.working_sentence(name),
        "inactive": alive.inactive_sentence(name),
        "inactive_2": alive.inactive_sentence(name, 1),
        "wait": core.wait_line(name),
        "status": last or "",
        "stale": stalestand.stale_sentence(name, 4, last),
        "stale_no_last": stalestand.stale_sentence(name, 4),
        "takt_question": statustakt.question(name),
        "role": relay.agent_role(name),
    }


@pytest.mark.parametrize("en", [False, True])
def test_every_fixed_sentence_with_agent_is_first_person(en):
    lang.set_current("en" if en else "de")
    solo.set_current(True)
    solo.set_present(True)
    for key, text in _agent_sentences("Claude").items():
        assert text, key
        assert "Claude" not in text, (key, text)
        assert "Delta" not in text, (key, text)
    prompt = core.core_normal("Claude")
    assert "Delta" not in prompt
    assert ("You are Claude" if en else "Du bist Claude") in prompt


def test_positive_control_without_agent_delta_is_himself():
    # Solo-Raum ohne Agent: Werksrolle, Delta-Gruß, dritte Person über den Agenten
    solo.set_current(True)
    assert solo.first_person() is False
    assert "Delta" in w.greeting_text(False)
    assert core.core_normal(None).startswith("Du bist Delta")
    texts = _agent_sentences("Claude")
    assert "Claude" in texts["unreachable"] and "Claude" in texts["busy"]
