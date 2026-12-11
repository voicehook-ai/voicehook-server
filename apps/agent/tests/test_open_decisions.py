"""Offene Entscheidungen für Operatoren (20.10.2026, live: "was heißt #15?", der Operator sah
die offene Frage eines Remote-Helfers nicht): der Worker listet per RPC (decisions.RPC_LIST)
alle OFFENEN Entscheidungen des Calls, auch die von Helfern (Relay mit sender, MCP, Bridge);
Bridge GET /api/bridge/decisions und MCP-Tool `decisions` reichen das durch. Nur Agenten im
Call, Menschen nie; ins Log nur Metadaten."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from mcp import Client

from agent import bridge, decisions
from agent import decisions as dm

from .test_bridge import (  # noqa: F401, F811  (_env autouse, client/live_server Fixtures)
    ROOM,
    FakeRoom,
    _env,
    _h,
    _join,
    client,
    live_server,
)
from .test_decide_bridge import WorkerSim, _multi_agent_opt_out  # noqa: F401
from .test_decisions import _PEERS, _board, _hub, _rpc
from .test_mcp_server import _data, _invite_url


async def _list(hub, caller: str) -> dict:  # noqa: ANN001
    return json.loads(await hub.list_rpc(SimpleNamespace(caller_identity=caller, payload="{}")))


# ----- Board / Hub ----------------------------------------------------------------

def test_board_open_listing_has_fields_age_and_sender():
    b, c = _board()
    one = b.apply("op-a", "dev2", {"question": "Kurz?", "options": ["kurz", "lang"], "recommend": 1,
                                   "context": "Worum es geht."})[1]
    b.apply("op-a", "dev2", {"question": "Merge?", "sender": "Mac: Produkt To-dos"})
    three = b.apply("op-b", "Claude", {"question": "Deploy?"})[1]
    b.decide(three["id"], "yes", None, "inhaber", "Inhaber", "click")
    c.t += 30
    rows = b.open_listing("op-b")
    assert [r["number"] for r in rows] == [1, 2]                    # nur offene, nach Nummer
    r1, r2 = rows
    assert r1 == {"id": one["id"], "number": 1, "question": "Kurz?", "options": ["kurz", "lang"],
                  "recommend": 1, "agent": "dev2", "from": "dev2", "state": "open",
                  "at": r1["at"], "age_s": 30, "mine": False, "context": "Worum es geht."}
    assert r2["sender"] == "Mac: Produkt To-dos" and r2["from"] == "dev2: Mac: Produkt To-dos"
    assert r2["options"] == [] and r2["recommend"] is None and "context" not in r2
    assert b.open_listing("op-a")[0]["mine"] is True


def test_hub_list_rpc_only_for_agents_and_logs_no_content(caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        hub, lp = _hub(*_PEERS.values())
        assert dm.RPC_LIST in lp.rpc
        await _rpc(hub, "dev2-bridge", {"question": "Soll Flamingo live?", "options": ["Pelikan", "Reiher"]})
        await _rpc(hub, "dev2-bridge", {"question": "Helferfrage Kranich?", "sender": "Mac: Storch"})
        out = await _list(hub, "claude-x")
        assert out["ok"] is True and out["count"] == 2
        assert [r["number"] for r in out["open"]] == [1, 2]
        assert out["open"][1]["sender"] == "Mac: Storch"
        assert (await _list(hub, "inhaber"))["status"] == 403         # Mensch: nie
        assert (await _list(hub, "unbekannt"))["status"] == 425
    asyncio.run(go())
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "[decide] list" in text
    for s in ("Flamingo", "Pelikan", "Reiher", "Kranich", "Storch"):
        assert s not in text


# ----- Bridge + MCP ---------------------------------------------------------------

class ListWorker(WorkerSim):
    async def rpc(self, caller: str, method: str, payload: str) -> str:
        data = SimpleNamespace(caller_identity=caller, payload=payload)
        if method == decisions.RPC_LIST:
            return await self.hub.list_rpc(data)
        assert method == decisions.RPC_METHOD
        return await self.hub.rpc(data)


@pytest.fixture
def worker(monkeypatch):
    w = ListWorker()

    def factory() -> FakeRoom:
        room = FakeRoom()

        async def perform_rpc(*, destination_identity: str, method: str, payload: str,
                              response_timeout: float = 10.0) -> str:
            me = next(s.identity for s in bridge.REGISTRY.sessions.values() if s.room is room)
            return await w.rpc(me, method, payload)
        room.local_participant.perform_rpc = perform_rpc
        return room
    monkeypatch.setattr(bridge, "ROOM_FACTORY", factory)
    return w


def test_rest_lists_open_decisions_of_all_agents_and_helpers(client, worker):  # noqa: F811
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    b = _join(client, name="Claude", identity="claude-bridge")["session"]
    one = client.post("/api/bridge/decide", headers=_h(a), json={"question": "Kurz?"}).json()
    asyncio.run(worker.hub.rpc(SimpleNamespace(caller_identity="dev2-bridge", payload=json.dumps(
        {"question": "Helfer fragt", "sender": "Mac: Produkt To-dos"}))))
    r = client.get("/api/bridge/decisions", headers=_h(b))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["count"] == 2
    assert [(d["number"], d.get("sender"), d["mine"]) for d in out["open"]] == [
        (1, None, False), (2, "Mac: Produkt To-dos", False)]
    assert out["open"][0]["id"] == one["id"] and isinstance(out["open"][0]["age_s"], int)
    mine = client.get("/api/bridge/decisions", headers=_h(a)).json()
    assert all(d["mine"] for d in mine["open"])


def test_rest_list_without_voicebot_is_503(client, worker):  # noqa: F811
    from .test_bridge import FakePart  # noqa: PLC0415

    FakeRoom.peers = [FakePart("host-user", kind=0)]
    a = _join(client, name="dev2")["session"]
    r = client.get("/api/bridge/decisions", headers=_h(a))
    assert r.status_code == 503 and "voicebot" in r.json()["detail"]


def test_mcp_decisions_tool_lists_open(live_server, worker, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    url = f"{live_server}/mcp"

    async def go():
        async with Client(url, mode="legacy") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert tools["decisions"].annotations.read_only_hint is True
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(ROOM), "label": "dev2",
                                                 "model": "claude-opus-5-5"}))
            h = j["session"]
            made = _data(await c.call_tool("decide", {"session": h, "question": "Kurz?"}))
            got = _data(await c.call_tool("decisions", {"session": h}))
            return made, got
    made, got = asyncio.run(go())
    assert got["count"] == 1 and got["open"][0]["id"] == made["id"] and got["open"][0]["mine"] is True
    assert "ok" not in got
