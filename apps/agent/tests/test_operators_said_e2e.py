"""E2E: zwei Operatoren im selben Raum sehen die says des jeweils anderen (operators_said).

Echter uvicorn-Server (Bridge REST + Remote-MCP), LiveKit gemockt: jede Session hat ihre
FakeRoom, der `Worker` unten spielt den LiveKit-Raum samt Voice-Worker. Er kennt alle
Teilnehmer mit den Attributen aus ihrem Join-Token (vh.name, vh.model), nimmt jedes
`operator.say` einer Session entgegen und veröffentlicht es wie worker.py als `transcript`
role=operator mit `op` = Identität und `speaker` = operator_speaker() an ALLE im Raum.
Kombinationen: Bridge+Bridge, Bridge+MCP, Bridge+CLI (CLI = entfernter Teilnehmer, der
jede transcript-Zeile nach `$D/out` druckt)."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from mcp import Client

from agent import bridge
from agent.worker import operator_speaker

from .test_bridge import (  # noqa: F401  (_env ist autouse, live_server eine Fixture)
    ROOM,
    FakePacket,
    FakePart,
    FakeRoom,
    _env,
    _wait,
    live_server,
)
from .test_mcp_server import _data, _invite_url


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


class Worker:
    """Der Raum: Teilnehmerliste (wie der Worker sie sieht) + Fan-out der transcript-Zeilen."""

    def __init__(self) -> None:
        self.remote_participants: dict[str, FakePart] = {}
        self.cli_out: list[dict] = []  # was ein CLI-Join nach $D/out druckt

    def admit(self, s: bridge.Session) -> None:
        c = _claims(s.room.connected_with[1])
        self.remote_participants[s.identity] = FakePart(
            s.identity, attributes=c.get("attributes") or {})
        s.room.local_participant.published.clear()  # Gruß/Board vor dem Test zählen nicht
        self._sync()

    def admit_cli(self, identity: str, name: str, model: str) -> None:
        self.remote_participants[identity] = FakePart(
            identity, attributes={"vh.role": "agent", "vh.name": name, "vh.model": model})
        self._sync()

    def _sessions(self) -> list[bridge.Session]:
        return list(bridge.REGISTRY.active())

    def _sync(self) -> None:
        for s in self._sessions():  # participant_connected: jeder sieht die anderen
            for ident, p in self.remote_participants.items():
                if ident != s.identity:
                    s.room.remote_participants[ident] = p

    def spoken(self, op: str, text: str) -> None:
        """worker.py _on_item: ein say wurde gesprochen -> transcript an alle."""
        msg = {"role": "operator", "text": text, "final": True, "op": op,
               "speaker": operator_speaker(self, op)}
        self.cli_out.append(msg)
        for s in self._sessions():
            s.loop.call_soon_threadsafe(s.room.emit, "data_received",
                                        FakePacket("transcript", msg, "voice-ai-1"))

    def pump(self) -> None:
        """Alle neu veröffentlichten operator.say der Sessions sprechen."""
        for s in self._sessions():
            pub = s.room.local_participant.published
            for topic, payload in list(pub):
                if topic == "operator.say":
                    self.spoken(s.identity, payload["text"])
            pub.clear()


def _sess(handle: str) -> bridge.Session:
    s = bridge.REGISTRY.get(handle)
    assert s is not None
    return s


async def _rest_join(c: httpx.AsyncClient, name: str, model: str) -> tuple[str, dict]:
    r = await c.post("/api/bridge/join", json={
        "invite_url": _invite_url(), "name": name, "model": model})
    assert r.status_code == 200, r.text
    j = r.json()
    return j["session"], {"Authorization": f"Bearer {j['session']}"}


async def _rest_say(c: httpx.AsyncClient, h: dict, text: str) -> None:
    r = await c.post("/api/bridge/say", headers=h, json={"text": text})
    assert r.status_code == 200, r.text


async def _rest_next(c: httpx.AsyncClient, h: dict) -> dict:
    return (await c.get("/api/bridge/next", headers=h, params={"timeout": 0.2})).json()


def _said(res: dict) -> list[tuple[str, str]]:
    return [(i["speaker"], i["text"]) for i in res.get("operators_said", [])]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4), FakePart("host-user", kind=0)]
    return Worker()


def test_bridge_plus_bridge(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c:
            ha, a = await _rest_join(c, "Claude", "opus-5.5")
            world.admit(_sess(ha))
            hb, b = await _rest_join(c, "OpenCode", "deepseek-v4")
            world.admit(_sess(hb))
            await _rest_say(c, a, "Ich baue den Fix.")
            await _rest_say(c, b, "Ich schreibe die Tests.")
            world.pump()
            _wait(lambda: _sess(ha).operators_said._items and _sess(hb).operators_said._items)
            return await _rest_next(c, a), await _rest_next(c, b)
    ra, rb = asyncio.run(go())
    assert _said(ra) == [("OpenCode", "Ich schreibe die Tests.")]
    assert ra["operators_said"][0]["model"] == "deepseek-v4"
    assert _said(rb) == [("Claude", "Ich baue den Fix.")]
    assert rb["operators_said"][0]["model"] == "opus-5.5"


def test_bridge_plus_mcp(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="auto") as m:
            ha, a = await _rest_join(c, "OpenCode", "deepseek-v4")
            world.admit(_sess(ha))
            j = _data(await m.call_tool("join", {"invite_url": _invite_url(), "name": "Claude",
                                                 "model": "claude-opus-5-5"}))
            hm = j["session"]
            world.admit(_sess(hm))
            await _rest_say(c, a, "Ich schreibe die Tests.")
            assert _data(await m.call_tool("say", {"session": hm, "text": "Ich baue den Fix."}))["ok"]
            world.pump()
            _wait(lambda: _sess(ha).operators_said._items and _sess(hm).operators_said._items)
            rm = _data(await m.call_tool("next", {"session": hm, "timeout": 0.2}))
            return await _rest_next(c, a), rm
    ra, rm = asyncio.run(go())
    assert _said(ra) == [("Claude", "Ich baue den Fix.")]
    assert _said(rm) == [("OpenCode", "Ich schreibe die Tests.")]
    assert rm["operators_said"][0]["model"] == "deepseek-v4"


def test_bridge_plus_cli(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c:
            ha, a = await _rest_join(c, "Claude", "opus-5.5")
            world.admit(_sess(ha))
            world.admit_cli("op-cli-1", "DeepSeek", "v3")
            world.spoken("op-cli-1", "Ich lese die Logs.")  # CLI-say, vom Worker gesprochen
            await _rest_say(c, a, "Ich baue den Fix.")
            world.pump()
            _wait(lambda: _sess(ha).operators_said._items)
            return await _rest_next(c, a), _sess(ha).identity
    ra, me = asyncio.run(go())
    assert _said(ra) == [("DeepSeek", "Ich lese die Logs.")]  # eigenes Echo fehlt
    assert ra["operators_said"][0]["model"] == "v3"
    # CLI-Seite: $D/out enthält die Zeile der Brücke mit Name und fremdem op
    bridge_lines = [m for m in world.cli_out if m["op"] == me]
    assert [(m["speaker"], m["text"]) for m in bridge_lines] == [("Claude", "Ich baue den Fix.")]
