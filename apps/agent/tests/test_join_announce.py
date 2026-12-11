"""Beitritts-Ansage (P0, Produktentscheidung 10.10., Raum 89WL): tritt ein Agent bei und sagt nichts
(auch mit quiet:true), sagt Delta nach ca. 3 s "<Label> ist jetzt im Call und hört zu.".
Spricht der Agent selbst (operator.say) im Fenster, keine Ansage. Mehrere Agenten im selben
Fenster: eine zusammengefasste Ansage. Je Identität einmal je Call; nur mit Mensch."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import lang as call_lang
from agent import worker


class Room:
    def __init__(self, *ps, age_s: float = 5.0):
        import datetime as dt

        self.remote_participants = {p.identity: p for p in ps}
        self.handlers: dict[str, list] = {}
        self.creation_time = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=age_s)
        self.metadata = ""

    def on(self, ev, cb):
        self.handlers.setdefault(ev, []).append(cb)

    def join(self, p):
        self.remote_participants[p.identity] = p
        for cb in self.handlers.get("participant_connected", []):
            cb(p)

    def data(self, topic, p):
        for cb in self.handlers.get("data_received", []):
            cb(SimpleNamespace(topic=topic, participant=p, data=b"{}"))


def human(i="gast-1"):
    return SimpleNamespace(identity=i, attributes={}, kind=0, name=i)


def agent(i, label):
    return SimpleNamespace(identity=i, attributes={"vh.role": "agent", "vh.name": label}, kind=0, name=label)


@pytest.fixture
def said(monkeypatch):
    out: list[tuple[str, bool]] = []
    monkeypatch.setattr(worker, "speak_notice", lambda s, text, live=False: out.append((text, live)))
    monkeypatch.setattr(worker, "JOIN_ANNOUNCE_S", 0.05)
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    return out


async def _run(room, session, live=False):
    worker.wire_join_announce(session, room, live=live)


async def test_quiet_agent_gets_announced(said):
    room, sess = Room(human()), SimpleNamespace(user_state="listening", agent_state="listening")
    await _run(room, sess)
    room.join(agent("promo-bridge-1", "Promo-Agent"))
    await asyncio.sleep(0.2)
    assert said == [("Promo-Agent ist jetzt im Call und hört zu.", False)]


async def test_agent_that_speaks_itself_is_not_announced(said):
    """say oder greet (die Bridge schickt greet als operator.say vom Agenten): keine Ansage."""
    room, sess = Room(human()), SimpleNamespace(user_state="listening", agent_state="listening")
    await _run(room, sess)
    a = agent("dev2-bridge-1", "dev2")
    room.join(a)
    room.data("operator.say", a)
    await asyncio.sleep(0.2)
    assert said == []


async def test_two_agents_one_combined_announcement_and_once_per_identity(said):
    room, sess = Room(human()), SimpleNamespace(user_state="listening", agent_state="listening")
    await _run(room, sess)
    d, p = agent("dev2-bridge-1", "dev2"), agent("promo-bridge-2", "Promo-Agent")
    room.join(d)
    room.join(p)
    await asyncio.sleep(0.2)
    room.join(d)   # Bridge-Restore nach Deploy: gleiche Identität, keine zweite Ansage
    await asyncio.sleep(0.2)
    assert said == [("dev2 und Promo-Agent sind jetzt im Call und hören zu.", False)]


async def test_english_live_and_no_human(said, monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    room, sess = Room(human()), SimpleNamespace(user_state="listening", agent_state="listening")
    await _run(room, sess, live=True)
    room.join(agent("x-1", "Promo-Agent"))
    await asyncio.sleep(0.2)
    assert said == [("Promo-Agent is in the call now and listening.", True)]
    said.clear()
    lonely = Room()
    await _run(lonely, sess)
    lonely.join(agent("y-1", "Solo"))
    await asyncio.sleep(0.2)
    assert said == []   # ohne Mensch keine Ansage


async def test_agents_already_there_when_worker_starts(said):
    a = agent("promo-bridge-1", "Promo-Agent")
    fresh, old = Room(human(), a, age_s=10), Room(human(), a, age_s=600)
    sess = SimpleNamespace(user_state="listening", agent_state="listening")
    await _run(fresh, sess)
    await asyncio.sleep(0.2)
    assert said == [("Promo-Agent ist jetzt im Call und hört zu.", False)]
    said.clear()
    await _run(old, sess)   # Neustart in laufenden Call: keine Ansage
    await asyncio.sleep(0.2)
    assert said == []


@pytest.mark.parametrize(("names", "de", "en"), [
    (["A"], "A ist jetzt im Call und hört zu.", "A is in the call now and listening."),
    (["A", "B", "C"], "A, B und C sind jetzt im Call und hören zu.", "A, B and C are in the call now and listening."),
    ([""], "Ein Agent ist jetzt im Call und hört zu.", "An agent is in the call now and listening."),
])
def test_texts(names, de, en, monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    assert worker.join_announce_text(names) == de
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert worker.join_announce_text(names) == en
