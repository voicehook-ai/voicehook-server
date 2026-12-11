"""Join idempotent (Vorfall 18.10.: 3 bis 10 Chips "Claude (Mac)"): gleicher Raum + gleiche
Agent-Identität (Label, sonst explizite identity) ersetzt die alte Bridge-/MCP-Session sofort
(LiveKit-Teilnehmer raus, alter Session-Token 410 bzw. next -> ended/replaced). Verschiedene
Labels bleiben beide drin. Ein Join, der auf den Menschen wartet, erzeugt keinen Teilnehmer;
ein abgebrochener Long-Poll verbindet nicht mehr, und ohne erstes next/say schickt der Server
kein stellvertretendes operator.alive (kein Chip für eine Session, die niemand bedient)."""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import HTTPException
from mcp import Client

from agent import agent_call, bridge, bridge_routes
from agent.tokens import mint_agent_call_invite

from .test_bridge import ROOM, FakeRoom, _env, _h, _join, client, live_server  # noqa: F401
from .test_mcp_server import _data, _egress_localhost, _run  # noqa: F401
from .test_mcp_server import _join as _mcp_join

LABEL = "Claude (Mac)"


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus ist seit #434 Default; diese Tests prüfen zwei Labels je Raum und
    schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0), wie test_bridge.py."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _active(room: str = ROOM) -> list[bridge.Session]:
    return [s for s in bridge.REGISTRY.active() if s.room_name == room]


# ----- REST ------------------------------------------------------------------------

def test_five_joins_same_label_leave_exactly_one_session(client):  # noqa: F811
    joins = [_join(client, label=LABEL) for _ in range(5)]
    act = _active()
    assert len(act) == 1 and act[0].label == LABEL
    rooms = FakeRoom.instances
    assert len(rooms) == 5
    assert all(r.disconnected for r in rooms[:4]) and not rooms[4].disconnected  # alte Teilnehmer raus
    for old in joins[:4]:
        h = _h(old["session"])
        assert client.post("/api/bridge/say", headers=h, json={"text": "x"}).status_code == 410
        ev = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
        assert ev["type"] == "ended" and ev["reason"] == "replaced" and ev["message"]
    h = _h(joins[-1]["session"])
    assert client.post("/api/bridge/say", headers=h, json={"text": "x"}).status_code == 200


def test_two_different_labels_both_stay(client):  # noqa: F811
    a = _join(client, label="Claude (Mac)")
    b = _join(client, label="Codex")
    assert len(_active()) == 2
    for j in (a, b):
        assert client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "x"}).status_code == 200
    assert not any(r.disconnected for r in FakeRoom.instances)


def test_same_label_in_other_room_is_not_replaced(client):  # noqa: F811
    _join(client, label=LABEL)
    _join(client, label=LABEL, invite_url="https://voicehook.ai/r/anderer-raum-XY12")
    assert len(bridge.REGISTRY.active()) == 2


def test_same_explicit_identity_replaces(client):  # noqa: F811
    _join(client, identity="mac-claude", label="A")
    _join(client, identity="mac-claude", label="B")
    act = _active()
    assert len(act) == 1 and act[0].label == "B"


def test_replace_keeps_room_files(client, monkeypatch):  # noqa: F811
    from agent import datachannel

    dropped: list[str] = []
    monkeypatch.setattr(datachannel.FILES, "drop_room", lambda room: dropped.append(room))
    _join(client, label=LABEL)
    _join(client, label=LABEL)
    assert dropped == []  # Ersetzen ist kein Call-Ende


# ----- MCP -------------------------------------------------------------------------

def test_mcp_five_joins_same_label_leave_one_and_old_token_is_dead(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            outs = [await _mcp_join(c, label=LABEL) for _ in range(5)]
            old = _data(await c.call_tool("say", {"session": outs[0]["session"], "text": "x"}))
            new = _data(await c.call_tool("say", {"session": outs[-1]["session"], "text": "x"}))
            return outs, old, new
    outs, old, new = _run(go())
    assert all("session" in o for o in outs), outs
    assert len(_active()) == 1
    assert "_error" in old and "replaced" in old["_error"]
    assert "_error" not in new


def test_mcp_two_labels_both_stay(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return [await _mcp_join(c, label=lbl) for lbl in ("Claude (Mac)", "Codex")]
    outs = _run(go())
    assert all("session" in o for o in outs) and len(_active()) == 2


@pytest.fixture
def mcp_url(live_server):  # noqa: F811
    return f"{live_server}/mcp"


# ----- waiting_for_human -----------------------------------------------------------

def _ac_url() -> str:
    inv = mint_agent_call_invite(ROOM, int(time.time() + 600), "o")
    return f"https://voicehook.ai/r/{ROOM}?invite={inv}"


def test_waiting_for_human_join_creates_no_participant(client, monkeypatch):  # noqa: F811
    async def waiting(room, timeout=None, **kw):  # noqa: ARG001
        return {"status": "waiting_for_human", "retry": True, "reason": "not_opened", "message": "m",
                "share_text": "s"}
    monkeypatch.setattr(agent_call, "wait_ready", waiting)
    for _ in range(5):
        j = _join(client, invite_url=_ac_url(), label=LABEL)
        assert j["status"] == "waiting_for_human" and "session" not in j
    assert FakeRoom.instances == [] and _active() == []  # kein LiveKit-Teilnehmer, kein Chip


def test_abandoned_wait_does_not_connect(client, monkeypatch):  # noqa: F811
    """Long-Poll, dessen Aufrufer schon weg ist (Timeout, neuer join): der Mensch kommt, aber
    die verwaiste Anfrage verbindet nicht mehr (sonst ein Teilnehmer, den niemand bedient)."""
    async def ready(room, timeout=None, **kw):  # noqa: ARG001
        return None  # Mensch ist da
    monkeypatch.setattr(agent_call, "wait_ready", ready)

    async def gone() -> bool:
        return True

    async def go():
        req = bridge_routes.JoinRequest(invite_url=_ac_url(), label=LABEL)
        with pytest.raises(HTTPException) as e:
            await bridge_routes.join_session(req, "1.2.3.4", gone=gone)
        return e.value.status_code
    assert client.portal.call(go) == 499
    assert FakeRoom.instances == [] and _active() == []


def test_no_proxy_alive_before_first_pickup(client, monkeypatch):  # noqa: F811
    """Chip im Browser nur mit frischem operator.alive: der Server schickt es erst, wenn der
    Agent seine Session wirklich abholt (next/say), nicht für einen Join ohne Abnehmer."""
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 10.0)
    j = _join(client, label=LABEL)
    s = _active()[0]
    room = FakeRoom.instances[-1]

    def alive() -> list:
        return [p for t, p in room.local_participant.published if t == "operator.alive"]

    client.portal.call(s.heartbeat, time.monotonic())
    assert alive() == []
    client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 0.1})
    s.alive_at = None
    client.portal.call(s.heartbeat, time.monotonic())
    assert alive() and alive()[-1]["alive"] is True


def test_concurrent_joins_same_label_converge_to_one(client):  # noqa: F811
    async def go():
        reqs = [bridge_routes.JoinRequest(invite_url=f"https://voicehook.ai/r/{ROOM}", label=LABEL)
                for _ in range(3)]
        return await asyncio.gather(*(bridge_routes.join_session(r, "1.2.3.4") for r in reqs))
    outs = client.portal.call(go)
    assert len(outs) == 3 and len(_active()) == 1
