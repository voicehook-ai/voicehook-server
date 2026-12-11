"""Menschen beim Beitreten/Verlassen kurz ansagen (humanannounce.py, Live-Fund 22.10.).
Vorher: nur Agenten (worker.wire_join_announce, _joined prüft is_operator_agent), Menschen nur
als stiller Kontext (participants.join_event "Nicht vorlesen")."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import humanannounce as ha
from agent import lang as call_lang
from agent import worker


@pytest.fixture(autouse=True)
def _fast(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setattr(ha, "JOIN_DELAY_S", 0.01)
    monkeypatch.setattr(ha, "LEAVE_GRACE_S", 0.03)
    monkeypatch.setattr(ha, "WAIT_S", 0.0)


class _Room:
    def __init__(self, *ps):
        self.remote_participants = {p.identity: p for p in ps}
        self.handlers: dict[str, list] = {}

    def on(self, ev, cb):  # noqa: ANN001
        self.handlers.setdefault(ev, []).append(cb)

    def join(self, p):  # noqa: ANN001
        self.remote_participants[p.identity] = p
        for cb in self.handlers.get("participant_connected", []):
            cb(p)

    def leave(self, p):  # noqa: ANN001
        self.remote_participants.pop(p.identity, None)
        for cb in self.handlers.get("participant_disconnected", []):
            cb(p)


def _h(ident, name=""):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, name=name, kind=0, attributes={})


def _agent(ident="morningbrief-bridge-22aa"):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, name="Morgenbriefing", kind=0, attributes={"vh.role": "agent"})


class _Sess:
    user_state = "listening"
    agent_state = "listening"

    def __init__(self):
        self.said: list[str] = []

    def say(self, text, **_kw):  # noqa: ANN001
        self.said.append(text)


def _wire(*present):  # noqa: ANN002, ANN202
    room, sess = _Room(*present), _Sess()
    ann = ha.wire_human_announce(sess, room, live=False, is_human=worker.is_human)
    return room, sess, ann


@pytest.mark.asyncio
async def test_second_human_join_announced_with_first_name():
    room, sess, _ = _wire(_h("gast-a", "Inhaber Lange"))
    room.join(_h("gast-b", "Samuel Bauer"))
    await asyncio.sleep(0.05)
    assert sess.said == ["Samuel ist jetzt im Call."]


@pytest.mark.asyncio
async def test_first_human_creator_and_agents_not_announced():
    room, sess, _ = _wire()
    room.join(_h("gast-a", "Inhaber"))            # erster Mensch / Raumersteller
    room.join(_agent())                          # Agent: eigener Weg (wire_join_announce)
    await asyncio.sleep(0.05)
    assert sess.said == []
    room.join(_h("gast-b", "Samuel"))
    await asyncio.sleep(0.05)
    room.leave(room.remote_participants["gast-a"])   # Ersteller geht: keine Ansage
    room.join(_h("gast-a2", "Inhaber"))               # Ersteller kommt zurück: keine Ansage
    await asyncio.sleep(0.06)
    assert sess.said == ["Samuel ist jetzt im Call."]


@pytest.mark.asyncio
async def test_second_tab_and_reload_not_announced():
    room, sess, _ = _wire(_h("gast-a", "Inhaber"), _h("gast-b", "Samuel"))
    room.join(_h("gast-b2", "Samuel"))           # zweiter Tab von Samuel
    await asyncio.sleep(0.05)
    room.leave(room.remote_participants["gast-b2"])  # Tab zu, Samuel bleibt: nichts
    await asyncio.sleep(0.05)
    room.leave(room.remote_participants["gast-b"])   # Reload: geht ...
    room.join(_h("gast-b3", "Samuel"))               # ... und kommt in der Frist zurück
    await asyncio.sleep(0.06)
    assert sess.said == []


@pytest.mark.asyncio
async def test_leave_announced_after_grace_and_nameless_skipped():
    room, sess, _ = _wire(_h("gast-a", "Inhaber"), _h("gast-b", "Samuel"))
    room.join(_h("gast-x"))                      # namenlos: nie ansagen
    await asyncio.sleep(0.03)
    room.leave(room.remote_participants["gast-b"])
    await asyncio.sleep(0.01)
    assert sess.said == []                       # Frist läuft noch
    await asyncio.sleep(0.06)
    assert sess.said == ["Samuel hat den Call verlassen."]


@pytest.mark.asyncio
async def test_no_rate_limit_and_wait_for_silence(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(ha, "WAIT_S", 0.5)
    room, sess, ann = _wire(_h("gast-a", "Inhaber"))
    sess.agent_state = "speaking"
    room.join(_h("gast-b", "Samuel"))
    await asyncio.sleep(0.05)
    assert sess.said == []                       # wartet, solange Delta spricht
    sess.agent_state = "listening"
    await asyncio.sleep(0.6)
    assert sess.said == ["Samuel ist jetzt im Call."]
    room.join(_h("gast-c", "Anna"))
    await asyncio.sleep(0.05)
    assert sess.said == ["Samuel ist jetzt im Call.", "Anna ist jetzt im Call."]   # kein Rate-Limit (23.10.)
    await ann._say("Anna ist jetzt im Call.", "join")
    assert sess.said[-1:] == ["Anna ist jetzt im Call."] and len(sess.said) == 2   # dieselbe Ansage nie zweimal


def test_english_texts(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "en")
    assert ha.join_text("Sam") == "Sam joined the call." and ha.leave_text("Sam") == "Sam left the call."


def test_worker_wires_human_announce():
    import inspect

    assert "wire_human_announce(session, ctx.room" in inspect.getsource(worker)
