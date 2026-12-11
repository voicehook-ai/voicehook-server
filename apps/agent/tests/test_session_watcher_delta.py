"""Delta kennt alle Teilnehmer (Produktentscheidung 29.10.2026): Rollen-Sätze für Router und Session Watcher,
Sessions im Call (name + Thema, dynamisch über delta.sessions), Erklärung für Neue, Vorstellung
des Session Watchers genau einmal je Call (auch bei Rückkehr). Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import bridge_routes, device_routes, participants, watch_sessions, worker
from agent import lang as call_lang
from agent.participants import participants_block, watcher_intro_text
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_join_announce import Room, agent, human
from agent.tests.test_multi_operator import _room
from agent.tests.test_say_queue import FakeSession

ROUTER = ("router-1", "Router · opus-5-5", "Agent")
WATCHER = ("caretaker-ab12cd34", "Session Watcher", "Agent")
HUMAN = ("u", "Inhaber", "Mensch")


@pytest.fixture(autouse=True)
def _de(monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: False)


def test_constants_match_device_routes():
    assert participants.WATCHER_IDENT == device_routes.CARETAKER_IDENT
    assert participants.WATCHER_ATTR == device_routes.CARETAKER_ATTR
    assert participants.TOPIC_SESSIONS == watch_sessions.TOPIC_SESSIONS


def test_label_is_session_watcher_in_both_languages(monkeypatch):
    from agent import server as srv

    monkeypatch.setitem(srv._ROOM_LANG, "r-de", "de")
    monkeypatch.setitem(srv._ROOM_LANG, "r-en", "en")
    assert device_routes._caretaker_label("r-de") == "Session Watcher" == device_routes._caretaker_label("r-en")


def test_block_without_roles_is_unchanged():
    b = participants_block([HUMAN])
    assert "Router" not in b and "Session Watcher" not in b and "Sessions im Call" not in b


def test_block_router_and_watcher_roles():
    b = participants_block([HUMAN, ROUTER, WATCHER])
    assert "Router ist der Haupt-Agent" in b and "verteilt Aufträge" in b
    assert "Session Watcher (Agent)" in b and "Soll <Name> mit Thema <Thema> in den Call?" in b
    assert "ein bis zwei Sätze" in b   # Erklärung für Neue
    assert "Sessions im Call" not in b   # keine Sessions gemeldet: keine Zeile


def test_block_sessions_line_name_and_topic():
    info = {"watcher": False, "sessions": [("Resend-Einrichtung", "Domain prüfen"), ("Preisseite", "")]}
    b = participants_block([HUMAN, WATCHER], info)
    assert "Sessions im Call: Resend-Einrichtung (Thema: Domain prüfen), Preisseite." in b


def test_hidden_watcher_is_listed():
    b = participants_block([HUMAN], {"watcher": True, "sessions": []})
    assert "Session Watcher (Agent)" in b and "Soll <Name>" in b
    assert "Session Watcher" not in participants_block([HUMAN], {"watcher": False, "sessions": []})   # Positivkontrolle
    only = participants_block([], {"watcher": True, "sessions": []})
    assert "außer dir (Delta) niemand" not in only and "Session Watcher (Agent)" in only


def test_block_english(monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    b = participants_block([HUMAN, ROUTER, WATCHER], {"watcher": False, "sessions": [("Setup", "Domain")]})
    assert "Router is the main agent" in b and "Should <name> join the call with topic <topic>?" in b
    assert "Sessions in the call: Setup (topic: Domain)." in b and "Session Watcher (agent)" in b
    assert "Der " not in b and "Soll " not in b


def test_router_match_is_case_insensitive_and_exact():
    assert "Haupt-Agent" in participants_block([("x", "ROUTER", "Agent")])
    assert "Haupt-Agent" not in participants_block([("x", "Routerino", "Agent")])


def test_participants_labels_watcher_plain():
    p = SimpleNamespace(identity="caretaker-ab12cd34", name="Session Watcher", kind=0,
                        attributes={"vh.role": "agent", "vh.name": "Session Watcher", "vh.model": "caretaker",
                                    "vh.caretaker": "visible"})
    room = SimpleNamespace(remote_participants={p.identity: p})
    out = participants.participants(room, is_human=lambda q: False, is_operator=lambda q: True)
    assert out[0][1] == "Session Watcher"
    assert participants.watcher_hidden_present(room) is False
    p.attributes["vh.caretaker"] = "hidden"
    assert participants.watcher_hidden_present(room) is True


async def test_sessions_update_dynamically_in_instructions():
    session, ag, room = FakeSession(), RelayAgent(instructions="x"), _room()
    ag.update_instructions = AsyncMock()
    ag.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, ag, room=room)
    people = [HUMAN, WATCHER]
    await h.on_participants(people, [], {"watcher": False})
    await h.on_sessions([("Resend-Einrichtung", "Domain prüfen")])
    assert "Resend-Einrichtung (Thema: Domain prüfen)" in ag.update_instructions.await_args.args[0]
    await h.on_sessions([("Resend-Einrichtung", "SPF"), ("Preisseite", "Layout")])
    last = ag.update_instructions.await_args.args[0]
    assert "Resend-Einrichtung (Thema: SPF), Preisseite (Thema: Layout)" in last and "Domain prüfen" not in last
    n = ag.update_instructions.await_count
    await h.on_sessions([("Resend-Einrichtung", "SPF"), ("Preisseite", "Layout")])   # unverändert: kein Update
    assert ag.update_instructions.await_count == n
    await h.on_sessions([])
    assert "Sessions im Call" not in ag.update_instructions.await_args.args[0]


async def test_sessions_before_people_are_kept():
    session, ag, room = FakeSession(), RelayAgent(instructions="x"), _room()
    ag.update_instructions = AsyncMock()
    ag.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, ag, room=room)
    await h.on_sessions([("Setup", "Mail")])
    await h.on_participants([HUMAN], [])
    assert "Setup (Thema: Mail)" in ag.update_instructions.await_args.args[0]


async def test_publish_in_call_only_on_change(monkeypatch):
    sent: list = []
    monkeypatch.setattr(bridge_routes, "lk_send_data", lambda room, topic, payload, identities=None: sent.append((room, topic, payload)) or True)
    monkeypatch.setattr(watch_sessions, "_SESS", {})
    monkeypatch.setattr(watch_sessions, "_PUB", {})

    def e(i, on):
        return {"id": i, "name": f"S{i}", "topic": "T", "last_active": None, "parent": None, "parent_name": "",
                "on": False, "in_call": on, "agent": ""}
    watch_sessions.put("r1", "Mac", [e("a", False)])
    assert await watch_sessions.publish_in_call("r1") is False and sent == []   # nie etwas im Call
    watch_sessions.put("r1", "Mac", [e("a", True)])
    assert await watch_sessions.publish_in_call("r1") is True
    assert sent == [("r1", "delta.sessions", {"sessions": [{"name": "Sa", "topic": "T"}]})]
    assert await watch_sessions.publish_in_call("r1") is False   # unverändert
    watch_sessions.put("r1", "Mac", [e("a", False)])
    assert await watch_sessions.publish_in_call("r1") is True and sent[-1][2] == {"sessions": []}   # Session geht


# ----- Vorstellung genau einmal -----------------------------------------------------------------

def watcher(visible=True):
    return SimpleNamespace(identity="caretaker-ab12cd34", kind=0, name="Session Watcher",
                           attributes={"vh.role": "agent", "vh.name": "Session Watcher",
                                       "vh.caretaker": "visible" if visible else "hidden"})


@pytest.fixture
def said(monkeypatch):
    out: list = []
    monkeypatch.setattr(worker, "speak_notice", lambda s, text, live=False: out.append((text, live)))
    monkeypatch.setattr(worker, "JOIN_ANNOUNCE_S", 0.05)
    monkeypatch.setattr(worker, "WATCHER_INTRODUCED", {})
    return out


def _sess():
    return SimpleNamespace(user_state="listening", agent_state="listening")


@pytest.mark.parametrize("visible", [True, False])
async def test_intro_exactly_once_even_with_rejoin(said, visible):
    room = Room(human())
    room.name = "raum-1"
    worker.wire_join_announce(_sess(), room, live=False)
    w = watcher(visible)
    room.join(w)
    await asyncio.sleep(0.2)
    assert said == [(watcher_intro_text(), False)] and "Session Watcher" in said[0][0]
    room.remote_participants.pop(w.identity)
    room.join(w)   # Rückkehr (Rechner-Reconnect, Deploy)
    await asyncio.sleep(0.2)
    assert len(said) == 1


async def test_intro_not_repeated_by_new_job_same_room(said):
    room = Room(human())
    room.name = "raum-2"
    worker.wire_join_announce(_sess(), room, live=False)
    room.join(watcher())
    await asyncio.sleep(0.2)
    room2 = Room(human(), watcher())   # neuer Worker-Job, Raum bekannt
    room2.name = "raum-2"
    worker.wire_join_announce(_sess(), room2, live=False)
    room2.join(watcher())
    await asyncio.sleep(0.2)
    assert len(said) == 1


async def test_intro_other_room_again_and_no_generic_join_line(said):
    room = Room(human())
    room.name = "raum-3"
    worker.wire_join_announce(_sess(), room, live=False)
    room.join(watcher())
    room.join(agent("dev2-bridge-1", "dev2"))
    await asyncio.sleep(0.2)
    assert [t for t, _l in said] == [watcher_intro_text(), "dev2 ist jetzt im Call und hört zu."]   # Positivkontrolle
    r4 = Room(human())
    r4.name = "raum-4"
    worker.wire_join_announce(_sess(), r4, live=False)
    r4.join(watcher())
    await asyncio.sleep(0.2)
    assert len(said) == 3


async def test_intro_english_and_live(said, monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    room = Room(human())
    room.name = "raum-5"
    worker.wire_join_announce(_sess(), room, live=True)
    room.join(watcher())
    await asyncio.sleep(0.2)
    assert said == [("The Session Watcher is in the call now: it shows which AI sessions are running on your "
                     "computer and brings them in on request.", True)]


async def test_no_intro_without_human(said):
    room = Room()
    room.name = "raum-6"
    worker.wire_join_announce(_sess(), room, live=False)
    room.join(watcher())
    await asyncio.sleep(0.2)
    assert said == []
