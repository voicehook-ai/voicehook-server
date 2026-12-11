"""humans_present in join und next, human_away beim Join ohne Menschen, human_rejoined
auch für spät gejointe Agenten (Fund 12.10.: Agent joint nach dem Gehen des Menschen,
next liefert nur timeout, er spricht ins Leere und legt einen zweiten Raum an)."""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from agent import bridge, freetier
from agent import server as srv

from .test_bridge import (  # noqa: F401  (_env ist autouse, live_server/client Fixtures)
    ROOM,
    FakePart,
    FakeRoom,
    _env,
    _h,
    _join,
    client,
    live_server,
)
from .test_mcp_server import _data, _run
from .test_mcp_server import _join as _mcp_join

_REAL_HAS_HUMAN = srv._room_has_human  # vor dem autouse-Stub (conftest: immer True) gemerkt
DELTA_LK = {"identity": "agent-AJ_x", "kind": "AGENT"}


def _no_human() -> None:
    """Raum existiert (Delta da), der Mensch ist gerade weg."""
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4)]


def test_mcp_join_after_human_left_reports_away_and_rejoined(live_server):  # noqa: F811
    _no_human()

    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            j = await _mcp_join(c)
            h = j["session"]
            idle = _data(await c.call_tool("next", {"session": h, "timeout": 0.3}))
            s = bridge.REGISTRY.get(h)
            back = FakePart("gast-zurueck", kind=0)
            s.room.remote_participants[back.identity] = back
            s.loop.call_soon_threadsafe(s.room.emit, "participant_connected", back)
            rejoined = _data(await c.call_tool("next", {"session": h, "timeout": 3}))
            await c.call_tool("leave", {"session": h})
            return j, idle, rejoined
    j, idle, rejoined = _run(go())
    assert j["humans_present"] == 0 and j["human_away"] is True
    assert "do not create a new room" in j["message"] and "next" in j["message"]
    assert idle["type"] == "timeout" and idle["humans_present"] == 0
    assert rejoined["type"] == "human_rejoined" and rejoined["humans_present"] == 1


def test_mcp_join_with_human_has_no_away_hint(live_server):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            j = await _mcp_join(c)
            nxt = _data(await c.call_tool("next", {"session": j["session"], "timeout": 0.2}))
            await c.call_tool("leave", {"session": j["session"]})
            return j, nxt
    j, nxt = _run(go())
    assert j["humans_present"] == 1 and "human_away" not in j
    assert nxt["type"] == "timeout" and nxt["humans_present"] == 1


def test_mcp_next_humans_present_after_human_left(live_server):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            h = (await _mcp_join(c))["session"]
            s = bridge.REGISTRY.get(h)
            human = s.room.remote_participants.pop("host-user")
            s.loop.call_soon_threadsafe(s.room.emit, "participant_disconnected", human)
            left = _data(await c.call_tool("next", {"session": h, "timeout": 3}))
            await c.call_tool("leave", {"session": h})
            return left
    left = _run(go())
    assert left["type"] == "human_left" and left["humans_present"] == 0


def test_rest_join_and_next_carry_humans_present(client):  # noqa: F811
    _no_human()
    j = _join(client)
    assert j["humans_present"] == 0 and j["human_away"] is True and "new room" in j["message"]
    r = client.get("/api/bridge/next", params={"timeout": 0.1}, headers=_h(j["session"])).json()
    assert r["type"] == "timeout" and r["humans_present"] == 0
    s = bridge.REGISTRY.get(j["session"])
    s.room.remote_participants["host-user"] = FakePart("host-user", kind=0)
    r = client.get("/api/bridge/next", params={"timeout": 0.1}, headers=_h(j["session"])).json()
    assert r["humans_present"] == 1
    client.post("/api/bridge/leave", headers=_h(j["session"]))


def test_rest_join_with_human_present(client):  # noqa: F811
    j = _join(client)
    assert j["humans_present"] == 1 and "human_away" not in j
    client.post("/api/bridge/leave", headers=_h(j["session"]))


# -- Runde 2: echter Operator-Gate-Pfad (conftest-Stub aufgehoben) -------------------
@pytest.fixture
def lk_parts(monkeypatch):
    """Echtes _room_has_human/_room_has_voice_agent; LiveKit ListParticipants liefert `parts`.
    Keine Startfrist (_HUMAN_TOKEN_AT leer): der Mensch hat seinen Token vor > 120 s geholt."""
    parts: list[dict] = []
    monkeypatch.setattr(srv, "_room_has_human", _REAL_HAS_HUMAN)
    monkeypatch.setattr(srv.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps({"participants": parts}).encode()))
    srv._HUMAN_TOKEN_AT.clear()
    _no_human()
    return parts


def test_join_while_human_briefly_away_waits_instead_of_409(client, lk_parts):  # noqa: F811
    lk_parts.append(DELTA_LK)  # Raum lebt: Delta wartet auf den Menschen (Frist läuft)
    j = _join(client)
    assert j["humans_present"] == 0 and j["human_away"] is True
    assert "do not create a new room" in j["message"]
    client.post("/api/bridge/leave", headers=_h(j["session"]))


def test_join_room_never_had_human_still_409(client, lk_parts):  # noqa: F811
    r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}",
                                              "name": "Claude", "model": "opus-5.5"})
    assert r.status_code == 409 and r.json()["detail"] == "no human in room"


def test_join_ended_room_with_delta_is_410(client, lk_parts):  # noqa: F811
    lk_parts.append(DELTA_LK)
    freetier.mark_room_ended(ROOM, "idle_no_human")  # Frist ohne Menschen vorbei
    r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}",
                                              "name": "Claude", "model": "opus-5.5"})
    assert r.status_code == 410


def test_human_present_real_gate_positive_control(client, lk_parts):  # noqa: F811
    lk_parts.extend([DELTA_LK, {"identity": "host-user", "kind": "STANDARD"}])
    FakeRoom.peers.append(FakePart("host-user", kind=0))
    j = _join(client)
    assert j["humans_present"] == 1 and "human_away" not in j
    client.post("/api/bridge/leave", headers=_h(j["session"]))


# -- Gruß nie in den leeren Raum: Delta spricht ihn einmal bei der Rückkehr ------------
def _says(s) -> list[str]:
    return [p["text"] for t, p in s.room.local_participant.published if t == "operator.say"]


def test_greet_deferred_until_human_returns_and_spoken_once(client):  # noqa: F811
    _no_human()
    j = _join(client, greet=True)
    h = _h(j["session"])
    s = bridge.REGISTRY.get(j["session"])
    assert _says(s) == [] and "greet deferred until the person is back" in j["notes"]
    assert "do not greet again" in j["message"]
    assert not any(a.startswith("say:") for a in j["context"]["first_actions"])
    human = FakePart("host-user", kind=0)

    def back():
        s.room.remote_participants[human.identity] = human
        s.room.emit("participant_connected", human)
    client.portal.call(back)
    r = client.get("/api/bridge/next", params={"timeout": 2}, headers=h).json()
    assert r["type"] == "human_rejoined" and r["greeted"] is True and "do not greet again" in r["text"]
    assert _says(s) == ["Hallo, hier ist Claude. Worum geht es?"]

    def away_and_back():
        s.room.remote_participants.pop(human.identity)
        s.room.emit("participant_disconnected", human)
        s.room.remote_participants[human.identity] = human
        s.room.emit("participant_connected", human)
    client.portal.call(away_and_back)
    assert client.get("/api/bridge/next", params={"timeout": 2}, headers=h).json()["type"] == "human_left"
    again = client.get("/api/bridge/next", params={"timeout": 2}, headers=h).json()
    assert again["type"] == "human_rejoined" and "greeted" not in again
    assert len(_says(s)) == 1  # nie doppelt
    client.post("/api/bridge/leave", headers=h)


def test_greet_with_human_present_is_spoken_at_join(client):  # noqa: F811
    j = _join(client, greet=True)
    s = bridge.REGISTRY.get(j["session"])
    assert _says(s) == ["Hallo, hier ist Claude. Worum geht es?"] and "greet pushed" in j["notes"]
    assert "human_away" not in j
    client.post("/api/bridge/leave", headers=_h(j["session"]))


# -- REST-Sessions melden human_left / human_rejoined (vorher nur MCP) -----------------
def test_rest_next_reports_human_left_and_rejoined(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    s = bridge.REGISTRY.get(j["session"])
    human = s.room.remote_participants["host-user"]

    def leave():
        s.room.remote_participants.pop("host-user")
        s.room.emit("participant_disconnected", human)
    client.portal.call(leave)
    left = client.get("/api/bridge/next", params={"timeout": 2}, headers=h).json()
    assert left["type"] == "human_left" and left["humans_present"] == 0 and left["grace_s"] > 0

    def back():
        s.room.remote_participants["host-user"] = human
        s.room.emit("participant_connected", human)
    client.portal.call(back)
    back_ev = client.get("/api/bridge/next", params={"timeout": 2}, headers=h).json()
    assert back_ev["type"] == "human_rejoined" and back_ev["humans_present"] == 1
    client.post("/api/bridge/leave", headers=h)


def test_restored_rest_session_reports_human_rejoined(monkeypatch):
    """bridge_restore: auch REST-Sessions verdrahten Presence; Mensch weg nach Neustart."""
    with TestClient(srv.app) as c:
        tok = _join(c)["session"]
    _no_human()  # nach dem Neustart ist der Mensch gerade weg (Delta hält den Raum)
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "DRAINING", False)
    with TestClient(srv.app) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(tok)).json()["humans_present"] == 0
        s = bridge.REGISTRY.get(tok)
        assert s.surface == "http"
        human = FakePart("host-user", kind=0)

        def back():
            s.room.remote_participants[human.identity] = human
            s.room.emit("participant_connected", human)
        c2.portal.call(back)
        r = c2.get("/api/bridge/next", params={"timeout": 2}, headers=_h(tok)).json()
        assert r["type"] == "human_rejoined"


# -- humans_present auch in info/status, room-state (SSE) ------------------------------
def test_info_status_and_room_state_carry_humans_present(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    for path in ("/api/bridge/info", "/api/bridge/status"):
        assert client.get(path, headers=h).json()["humans_present"] == 1
    s = bridge.REGISTRY.get(j["session"])
    assert s.room_state()["humans_present"] == 1
    s.room.remote_participants.pop("host-user")
    assert client.get("/api/bridge/info", headers=h).json()["humans_present"] == 0
    assert s.room_state() == {"type": "room-state", "peers": s.peers(), "humans_present": 0}
    client.post("/api/bridge/leave", headers=h)


def test_session_has_presence_from_init():
    import asyncio

    async def mk():
        return bridge.Session(token_hash="x", room_name="r", identity="i", ip="1.2.3.4",
                              room=FakeRoom(), idle_timeout_s=0, max_s=None)
    s = asyncio.run(mk())
    assert s.presence == {"left": False} and s.greet_on_return == ""
