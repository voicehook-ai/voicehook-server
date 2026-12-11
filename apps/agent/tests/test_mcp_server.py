"""Remote-MCP /mcp (apps/agent/mcp_server.py) über echtes HTTP mit dem offiziellen
MCP-SDK-Client, LiveKit gemockt (FakeRoom aus test_bridge). Beide Protokoll-Wege:
"legacy" (initialize-Handshake, 2025-xx, wie Claude Code/claude.ai heute) und "auto"
(2026-07-28, ohne Handshake)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from agent import bridge, bridge_store, mcp_server
from agent.server import app
from agent.tokens import mint_invite

from .test_bridge import (  # noqa: F401  (_env ist autouse, live_server eine Fixture)
    ROOM,
    SECRET,
    FakePacket,
    FakePart,
    FakeRoom,
    _env,
    live_server,
)

MODES = ["legacy", "auto"]


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _invite_url(room: str = ROOM) -> str:
    return f"https://voicehook.ai/r/{room}?invite={mint_invite(room, 600, secret=SECRET)}"


def _data(res) -> dict:
    """Strukturiertes Ergebnis eines Tool-Aufrufs (oder der Fehlertext)."""
    if res.is_error:
        return {"_error": " ".join(getattr(c, "text", "") for c in res.content)}
    return res.structured_content


def _run(coro):
    return asyncio.run(coro)


async def _join(c: Client, room: str = ROOM, **kw) -> dict:
    args = {"invite_url": _invite_url(room), "name": "Claude", "model": "claude-opus-5-5", **kw}
    return _data(await c.call_tool("join", args))


@pytest.fixture
def mcp_url(live_server):  # noqa: F811
    return f"{live_server}/mcp"


@pytest.fixture(autouse=True)
def _egress_localhost(monkeypatch):
    """Alle Testaufrufe kommen von 127.0.0.1; die meisten Tests behandeln das wie ein
    bekanntes Egress-Netz (claude.ai), der IP-Test setzt es selbst zurück."""
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)  # Prozess-Zustand, andere Tests setzen ihn


# ----- Werkzeuge -----------------------------------------------------------------

def test_tools_have_titles_annotations_and_schemas(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    tools = _run(go())
    assert set(tools) == {"create_call", "join", "next", "say", "status", "activity", "show", "ui", "decide", "decisions",
                          "send_data", "add_vocab", "leave", "tasks", "task", "helper_credential", "helper_status", "helper_activity", "helper_show",
                          "helper_decide", "helper_next", "goals", "feedback"}
    for t in tools.values():
        assert t.title and t.description and t.annotations is not None
    assert tools["next"].annotations.read_only_hint is True
    assert tools["leave"].annotations.destructive_hint is True
    assert tools["say"].annotations.destructive_hint is True   # overwrite/revise verwirft says
    assert tools["join"].input_schema["required"] == ["invite_url"]  # label/name optional (09.10.)
    assert tools["next"].input_schema["properties"]["timeout"]["maximum"] == 50
    for name in ("next", "say", "status", "activity", "show", "decide", "send_data", "leave"):
        assert "session" in tools[name].input_schema["required"]


# ----- join ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_join_without_invite_is_rejected_even_in_transition(mcp_url, monkeypatch, mode):
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "0")  # REST ließe das (Übergang) zu

    async def go():
        async with Client(mcp_url, mode=mode) as c:
            no_inv = _data(await c.call_tool("join", {"invite_url": f"https://voicehook.ai/r/{ROOM}",
                                                       "name": "C"}))
            bad = _data(await c.call_tool("join", {
                "invite_url": f"https://voicehook.ai/r/{ROOM}?invite=garbage", "name": "C"}))
            foreign = mint_invite("other-room-ZZ99", 600, secret=SECRET)
            other = _data(await c.call_tool("join", {
                "invite_url": f"https://voicehook.ai/r/{ROOM}?invite={foreign}", "name": "C"}))
            return no_inv, bad, other
    no_inv, bad, other = _run(go())
    assert "403: operator invite required" in no_inv["_error"]
    assert "403: invalid invite" in bad["_error"]
    assert "403: invalid invite: room mismatch" in other["_error"]
    assert not FakeRoom.instances


@pytest.mark.parametrize("mode", MODES)
def test_full_cycle_join_say_status_activity_next_leave(mcp_url, mode):
    async def go():
        async with Client(mcp_url, mode=mode) as c:
            j = await _join(c, greet=False)
            h = j["session"]
            s = bridge.REGISTRY.get(h)
            out = {"join": j, "surface": s.surface}
            out["say"] = _data(await c.call_tool("say", {"session": h, "text": "Hallo, worum geht es?"}))
            out["status"] = _data(await c.call_tool("status", {
                "session": h, "doing": "baut den Fix, ETA 2 Minuten", "open": ["Tests"],
                "done": ["Analyse"], "faq": [{"q": "Wann live?", "a": "in zwei Minuten"}]}))
            out["activity"] = _data(await c.call_tool("activity", {"session": h, "text": "Tests laufen"}))
            s.loop.call_soon_threadsafe(s.room.emit, "data_received", FakePacket(
                "transcript", {"role": "user", "text": "Wie weit bist du?"}, "voice-ai-1"))
            out["next"] = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            out["next2"] = _data(await c.call_tool("next", {"session": h, "timeout": 0.2}))
            out["leave"] = _data(await c.call_tool("leave", {"session": h, "say": "Danke, bis bald!"}))
            out["after"] = {t: _data(await c.call_tool(t, args)) for t, args in (
                ("next", {"session": h, "timeout": 0}), ("say", {"session": h, "text": "x"}),
                ("leave", {"session": h}))}
            return out
    o = _run(go())
    j = o["join"]
    assert set(j) >= {"session", "room", "lang"} and not {"notice", "share", "instructions"} & set(j)
    assert j["room"] == ROOM and j["lang"] == "de" and o["surface"] == "mcp"
    assert o["say"] == {"ok": True, "seq": 1}
    assert o["status"].pop("warnings")  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert o["status"] == {"ok": True, "humans_present": 1}  # Menschen im Raum (12.10.)
    assert o["activity"]["ok"] and o["activity"]["line"].endswith("note: Tests laufen")
    assert o["next"]["type"] == "user" and o["next"]["text"] == "Wie weit bist du?"
    assert o["next"]["board_now"]["doing"] == "baut den Fix, ETA 2 Minuten"
    assert o["next2"]["type"] == "timeout"
    assert o["leave"] == {"ok": True, "type": "leaving"}
    for t, res in o["after"].items():  # nach leave ist der Handle ungültig, auch für next
        assert res["_error"].endswith("404: unknown or expired bridge session"), t
    room = FakeRoom.instances[-1]
    topics = [t for t, _ in room.local_participant.published]
    assert topics[:4] == ["operator.activity", "operator.say", "operator.status", "operator.activity"]
    assert room.local_participant.published[0][1]["lines"][0].endswith(" ist dazugekommen")
    assert room.local_participant.published[1][1]["mode"] == "append"
    board = room.local_participant.published[2][1]
    assert board["faq"] == [{"q": "Wann live?", "a": "in zwei Minuten"}]
    assert ("operator.say", "Danke, bis bald!") in [(t, p.get("text")) for t, p in
                                                     room.local_participant.published]
    assert room.disconnected


@pytest.mark.parametrize("mode", MODES)
def test_next_carries_operators_said_of_others_not_own_echo(mcp_url, mode):
    """Zweiter Operator (CLI, entfernter Teilnehmer) spricht: MCP-`next` liefert seinen Satz
    mit Namen und Modell als operators_said, das eigene Echo nie; weckt `next` nicht."""
    FakeRoom.peers = FakeRoom.peers + [
        FakePart("op-deepseek", attributes={"vh.role": "agent", "vh.model": "v3"})]

    async def go():
        async with Client(mcp_url, mode=mode) as c:
            h = (await _join(c))["session"]
            s = bridge.REGISTRY.get(h)
            for payload in (
                {"role": "operator", "text": "Ich lese die Logs.", "speaker": "DeepSeek",
                 "op": "op-deepseek", "final": True},
                {"role": "operator", "text": "Mein eigener Satz", "speaker": "Claude",
                 "op": s.identity, "final": True},
            ):
                s.loop.call_soon_threadsafe(s.room.emit, "data_received",
                                            FakePacket("transcript", payload, "voice-ai-1"))
            r1 = _data(await c.call_tool("next", {"session": h, "timeout": 0.3}))
            s.loop.call_soon_threadsafe(s.room.emit, "data_received", FakePacket(
                "transcript", {"role": "user", "text": "Und?"}, "voice-ai-1"))
            r2 = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            return r1, r2
    r1, r2 = _run(go())
    assert r1["type"] == "timeout"
    assert r1["operators_said"] == [
        {"speaker": "DeepSeek", "op": "op-deepseek", "model": "v3", "text": "Ich lese die Logs.",
         "addressed_to": [], "addressed_to_you": False, "to_human": True}]
    assert r2["type"] == "user" and "operators_said" not in r2  # einmal ausgeliefert


@pytest.mark.parametrize("mode", MODES)
def test_send_data_and_receive_in_next(mcp_url, mode):
    """Datenkanal per MCP: send_data nur an den adressierten Operator (destination_identities),
    Empfang als next type data; unbekanntes Ziel 404 mit Labels, zu groß 413."""
    import base64

    from agent import datachannel

    FakeRoom.peers = FakeRoom.peers + [
        FakePart("op-b", attributes={"vh.role": "agent", "vh.name": "Bert"})]

    async def go():
        async with Client(mcp_url, mode=mode) as c:
            h = (await _join(c, greet=False))["session"]
            s = bridge.REGISTRY.get(h)
            out = {"json": _data(await c.call_tool("send_data", {
                "session": h, "to": "Bert", "kind": "json", "payload": {"a": [1, 2]}, "name": "a.json"}))}
            out["file"] = _data(await c.call_tool("send_data", {
                "session": h, "to": "*", "kind": "file", "payload": base64.b64encode(b"PDF").decode(),
                "name": "a.pdf", "mime": "application/pdf"}))
            out["unknown"] = _data(await c.call_tool("send_data", {
                "session": h, "to": "Zora", "kind": "text", "payload": "x"}))
            out["big"] = _data(await c.call_tool("send_data", {
                "session": h, "to": "Bert", "kind": "text", "payload": "x" * (bridge.MAX_PAYLOAD_BYTES + 1)}))
            s.loop.call_soon_threadsafe(s.room.emit, "data_received", FakePacket(
                datachannel.TOPIC, {"id": "m1", "to": "Claude", "to_identities": [s.identity], "kind": "text",
                                    "payload": "Ergebnis"}, "op-b"))
            out["next"] = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            lp = s.room.local_participant
            out["sent"] = [(p, d) for (t, p), d in zip(lp.published, lp.dest, strict=True)
                           if t == datachannel.TOPIC]
            return out
    out = _run(go())
    assert out["json"]["to"] == ["Bert"] and out["json"]["size"] == len(b'{"a": [1, 2]}') and out["json"]["id"]
    assert out["file"]["to"] == ["Bert"] and out["file"]["size"] == 3
    assert "404: unknown target" in out["unknown"]["_error"] and "Bert" in out["unknown"]["_error"]
    assert "413: data packet too large" in out["big"]["_error"]
    assert [d for _, d in out["sent"]] == [["op-b"], ["op-b"]]
    assert out["sent"][0][0]["payload"] == {"a": [1, 2]} and out["sent"][1][0]["mime"] == "application/pdf"
    n = out["next"]
    assert n["type"] == "data" and n["from"] == "Bert" and n["payload"] == "Ergebnis" and n["kind"] == "text"


def test_ended_call_is_reported_by_next_then_tools_fail(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            h = (await _join(c))["session"]
            s = bridge.REGISTRY.get(h)
            s.loop.call_soon_threadsafe(s.room.emit, "disconnected", 4)  # ROOM_DELETED
            ended = _data(await c.call_tool("next", {"session": h, "timeout": 3}))
            say = _data(await c.call_tool("say", {"session": h, "text": "x"}))
            return ended, say
    ended, say = _run(go())
    assert ended["type"] == "ended"
    assert "410: session ended" in say["_error"]


# ----- next: Keepalive -------------------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_next_sends_progress_keepalive_while_waiting(mcp_url, monkeypatch, mode):
    monkeypatch.setattr(mcp_server, "PROGRESS_EVERY_S", 0.2)
    seen: list[tuple] = []

    async def on_progress(progress, total, message):
        seen.append((progress, total, message))

    async def go():
        async with Client(mcp_url, mode=mode) as c:
            h = (await _join(c))["session"]
            t0 = time.monotonic()
            r = _data(await c.call_tool("next", {"session": h, "timeout": 1.1},
                                        progress_callback=on_progress))
            return r, time.monotonic() - t0
    r, took = _run(go())
    assert r["type"] == "timeout" and 1.0 <= took < 5
    assert len(seen) >= 3
    assert all(t == 1.1 and m == "waiting for the user" for _, t, m in seen)
    assert [p for p, _, _ in seen] == sorted(p for p, _, _ in seen)


def test_next_timeout_is_capped_at_50(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            h = (await _join(c))["session"]
            return _data(await c.call_tool("next", {"session": h, "timeout": 120}))
    assert "timeout" in _run(go())["_error"]


def test_next_returns_at_once_while_draining(mcp_url, monkeypatch):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            h = (await _join(c))["session"]
            monkeypatch.setattr(bridge, "DRAINING", True)
            t0 = time.monotonic()
            r = _data(await c.call_tool("next", {"session": h, "timeout": 30}))
            return r, time.monotonic() - t0
    r, took = _run(go())
    assert r["type"] == "timeout" and r["reconnect"] is True and took < 3


# ----- Limits ----------------------------------------------------------------------

def test_five_parallel_sessions_from_one_egress_ip(mcp_url):
    """claude.ai: alle Nutzer aus 160.79.104.0/21 -> kein IP-Limit (hier 127.0.0.0/8)."""
    rooms = ["blau-tiger-wald-AB12", "rot-adler-berg-CD34", "gruen-fuchs-tal-EF56"]

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            joins = await asyncio.gather(*(_join(c, rooms[i % 3], name=f"Claude{i}") for i in range(6)))
            handles = [j["session"] for j in joins]
            nexts = await asyncio.gather(*(c.call_tool("next", {"session": h, "timeout": 0.3})
                                           for h in handles))
            return joins, [_data(n) for n in nexts]
    joins, nexts = _run(go())
    assert all("session" in j for j in joins), joins
    assert all(n["type"] == "timeout" for n in nexts)
    assert len(bridge.REGISTRY.active()) == 6


def test_room_limit_still_applies_on_egress_ip(mcp_url, monkeypatch):
    monkeypatch.setattr(bridge, "MAX_SESSIONS_PER_ROOM", 2)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return [await _join(c, name=f"C{i}") for i in range(3)]  # verschiedene Agenten
    res = _run(go())
    assert "session" in res[0] and "session" in res[1]
    assert res[2]["_error"].endswith("429: too many bridge sessions in this room")


def test_join_rate_limit_per_room(mcp_url, monkeypatch):
    monkeypatch.setattr(bridge, "JOIN_LIMIT_ROOM", 2)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            out = [await _join(c) for _ in range(3)]
            out.append(await _join(c, "rot-adler-berg-CD34"))  # anderer Raum: eigenes Fenster
            return out
    res = _run(go())
    assert "session" in res[0] and "session" in res[1] and "session" in res[3]
    assert res[2]["_error"].endswith("429: too many joins for this room, try again later")


def test_invalid_invites_do_not_burn_the_room_budget(mcp_url, monkeypatch):
    monkeypatch.setattr(bridge, "JOIN_LIMIT_ROOM", 2)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            for _ in range(5):
                await c.call_tool("join", {"invite_url": f"https://voicehook.ai/r/{ROOM}?invite=x.y.z",
                                           "name": "C"})
            return await _join(c)
    assert "session" in _run(go())


def test_ip_limit_still_applies_outside_egress_nets(mcp_url, monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    monkeypatch.setattr(bridge, "MAX_SESSIONS_PER_IP", 1)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _join(c), await _join(c, "rot-adler-berg-CD34")
    a, b = _run(go())
    assert "session" in a
    assert b["_error"].endswith("429: too many bridge sessions from this address")


def test_global_join_limit(mcp_url, monkeypatch):
    monkeypatch.setattr(bridge, "JOIN_LIMIT_TOTAL", 2)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return [await _join(c, r) for r in ("blau-tiger-wald-AB12", "rot-adler-berg-CD34",
                                                 "gruen-fuchs-tal-EF56")]
    res = _run(go())
    assert res[2]["_error"].endswith("429: too many joins, try again later")


def test_rest_bridge_egress_ip_has_no_ip_limit(monkeypatch):
    """Gleiche Regel für /api/bridge/join (X-Forwarded-For von Caddy)."""
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    rooms = ["blau-tiger-wald-AB12", "rot-adler-berg-CD34"]
    n = iter(range(100))  # je Join ein eigener Agent (gleiches Label ersetzt, Join idempotent)
    with TestClient(app) as c:
        def join(room, ip):
            return c.post("/api/bridge/join", headers={"X-Forwarded-For": ip}, json={
                "invite_url": _invite_url(room), "name": f"C{next(n)}", "model": "m"}).status_code
        assert [join(rooms[i % 2], "160.79.105.7") for i in range(6)] == [200] * 6
        # andere IP: Raumlimit (4) gilt weiter, IP-Limit (4) auch
        assert [join(rooms[0], "203.0.113.9") for _ in range(2)] == [200, 429]
        assert [join("gruen-fuchs-tal-EF56", "203.0.113.9") for _ in range(4)] == [200] * 3 + [429]


def test_egress_trusted_parsing(monkeypatch):
    monkeypatch.delenv("VH_BRIDGE_EGRESS_NETS", raising=False)
    assert bridge.egress_trusted("160.79.104.1") and bridge.egress_trusted("160.79.111.254")
    assert not bridge.egress_trusted("160.79.112.1") and not bridge.egress_trusted("unknown")
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "")
    assert not bridge.egress_trusted("160.79.104.1")
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "bogus, 10.0.0.0/8")
    assert bridge.egress_trusted("10.1.2.3")


# ----- Sicherheit / Datenschutz ----------------------------------------------------

@pytest.fixture
def prod_like_server(monkeypatch):
    """uvicorn wie auf der Box (__main__._serve_http: log_config=None, Access-Log an), damit
    auch uvicorn.access-Zeilen im Log-Capture landen."""
    import logging
    import socket
    import threading

    import uvicorn

    # andere Fixtures (log_level="warning") stellen uvicorn.* prozessweit leiser
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.INFO)
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    end = time.monotonic() + 10
    while not server.started and time.monotonic() < end:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    th.join(5)


def test_no_content_handle_or_invite_in_logs_or_errors(prod_like_server, caplog, monkeypatch):
    """Produktregel 09.10.: keine Gesprächsinhalte im Log, auch nicht gekürzt, auch nicht in
    Fehlerpfaden; dazu nie Handle oder Einladung. Alle Tools, Fehlerfälle, DEBUG an."""
    caplog.set_level("DEBUG")
    monkeypatch.setattr(bridge, "MAX_PAYLOAD_BYTES", 300)  # Board zu groß -> 413-Pfad
    monkeypatch.setattr(bridge, "SEND_LIMIT", 2)           # say + status, danach 429
    inv = mint_invite(ROOM, 600, secret=SECRET)
    url = f"https://voicehook.ai/r/{ROOM}?invite={inv}"
    needles = {"SAY-INHALT-7731", "BOARD-DOING-5521", "BOARD-OPEN-6612", "BOARD-DONE-7713",
               "FAQ-FRAGE-8814", "FAQ-ANTWORT-9915", "AKTIVITAET-1116", "NUTZER-SAGT-2217",
               "DELTA-SAGT-3318", "TSCHUESS-4419", "LANGER-TEXT-5520", "FALSCH-MODE-6621",
               "UNGUELTIG-INV-7722"}

    async def go():
        async with Client(prod_like_server, mode="legacy") as c:
            call = c.call_tool
            j = _data(await call("join", {"invite_url": url, "name": "Claude", "model": "m"}))
            h = j["session"]
            s = bridge.REGISTRY.get(h)
            errs = [
                _data(await call("join", {"invite_url": f"https://voicehook.ai/r/{ROOM}?invite=UNGUELTIG-INV-7722",
                                          "name": "C"})),
                _data(await call("join", {"invite_url": f"https://voicehook.ai/r/{ROOM}", "name": "C"})),
                _data(await call("say", {"session": h, "text": "LANGER-TEXT-5520 " * 400})),
                _data(await call("say", {"session": h, "text": "x", "mode": "FALSCH-MODE-6621"})),
                _data(await call("say", {"session": h + "zz", "text": "SAY-INHALT-7731"})),
                _data(await call("status", {"session": h, "doing": "BOARD-DOING-5521",
                                            "open": ["BOARD-OPEN-6612"] * 20})),
            ]
            await call("say", {"session": h, "text": "SAY-INHALT-7731"})
            await call("status", {"session": h, "doing": "BOARD-DOING-5521", "open": ["BOARD-OPEN-6612"],
                                  "done": ["BOARD-DONE-7713"],
                                  "faq": [{"q": "FAQ-FRAGE-8814", "a": "FAQ-ANTWORT-9915"}]})
            await call("activity", {"session": h, "text": "AKTIVITAET-1116"})
            errs += [_data(await call("say", {"session": h, "text": "SAY-INHALT-7731"}))
                     for _ in range(2)]  # SEND_LIMIT 2 -> 429
            for role, text in (("agent", "DELTA-SAGT-3318"), ("user", "NUTZER-SAGT-2217")):
                s.loop.call_soon_threadsafe(s.room.emit, "data_received",
                                            FakePacket("transcript", {"role": role, "text": text}, "voice-ai-1"))
            nxt = _data(await call("next", {"session": h, "timeout": 5}))
            await call("leave", {"session": h, "say": "TSCHUESS-4419"})
            errs.append(_data(await call("next", {"session": h, "timeout": 0})))
            errs.append(_data(await call("activity", {"session": h, "text": "AKTIVITAET-1116"})))
            return h, nxt, errs
    h, nxt, errs = _run(go())
    assert nxt["type"] == "user" and nxt["text"] == "NUTZER-SAGT-2217"  # Positivkontrolle: kam an
    assert nxt["agent_said"] == ["DELTA-SAGT-3318"]
    text = caplog.text
    assert "POST /mcp" in text and "[bridge] join" in text  # Positivkontrolle: es wurde geloggt
    leaks = sorted(n for n in needles | {h, inv, url} if n in text)
    assert leaks == [], [(r.name, r.getMessage()[:120]) for r in caplog.records
                         if any(n in r.getMessage() for n in leaks)]
    assert all("_error" in e for e in errs), errs
    for e in errs:
        assert h not in e["_error"] and inv not in e["_error"]
        # Ausnahme: ein ungültiger `mode` (Enum im Schema) wird vom SDK zitiert; kein Inhalt
        assert not any(n in e["_error"] for n in needles - {"FALSCH-MODE-6621"}), e
    import re
    codes = [re.search(r"(\d{3}): |validation error|Input should", e["_error"]) for e in errs]
    codes = [m.group(1) or "schema" if m else e["_error"] for m, e in zip(codes, errs, strict=True)]
    assert codes == ["403", "403", "400", "schema", "404", "413", "429", "429", "404", "404"], errs
    assert errs[2]["_error"].endswith("400: invalid arguments: text")


def test_session_store_keeps_surface_for_restart(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return (await _join(c))["session"]
    h = _run(go())
    rows = bridge_store.load()
    row = next(r for r in rows if r["token_hash"] == bridge.hash_token(h))
    assert row["surface"] == "mcp" and h not in json.dumps(rows)


def test_stale_error_names_mcp_tools():
    msg = bridge.stale_error_message(90, 75, "mcp")
    assert "Tool status" in msg and "Tool activity" in msg and "/api/bridge" not in msg
    assert "POST /api/bridge/status" in bridge.stale_error_message(90, None)


def test_mcp_route_is_proxied_like_api_by_caddy():
    """Caddy reicht /mcp an die API durch, komprimiert es nicht (SSE) und der
    Scanner-Proben-Filter trifft es nicht."""
    import re
    from pathlib import Path

    caddy = (Path(__file__).resolve().parents[3] / "infra/caddy/Caddyfile.tmpl").read_text()
    assert re.search(r"@api path [^\n]*\s/mcp(\s|$)", caddy)
    assert re.search(r"@enc not path [^\n]*/mcp", caddy)
    probe = re.search(r"@probe path_regexp probe (\S+)", caddy).group(1)
    assert not re.search(probe.replace("(?i)", ""), "/mcp", re.IGNORECASE)


def test_mcp_skill_served_copy_identical_and_tools_only():
    """Kanonischer MCP-Skill (Plugin voicehook-join ab 1.2.0) = ausgelieferte Kopie unter
    voicehook.ai/agent/mcp/SKILL.md; nur MCP-Tools: kein curl, keine CLI, kein Bearer."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    skill = root / "skills" / "voicehook-join-mcp" / "SKILL.md"
    served = root / "web" / "agent" / "mcp" / "SKILL.md"
    assert skill.read_bytes() == served.read_bytes()
    text = skill.read_text()
    assert len(text.splitlines()) <= 199  # +Zugang owner_agent/caller_agent (08.12., eine Zeile), +Watcher im eigenen Text (29.11., Plugin-Verzeichnis: kein Befehl aus Servertext), +harte Regel nach create_call (21.10.), +show-Erklärbild, +decide, +5xx-Retry (10.10.), +send_data (17.10.), +voicebot_left/back (19.10.), +add_vocab (19.10.), +ui, +human_state (19.10. abends)
    # Pfadwahl (Produktentscheidung 19.10., "A") nennt CLI und Bridge beim Namen; nur dort, ohne Install-Befehl
    head = '## Which path: MCP, CLI or bridge?'
    start = text.index(head)
    rest = text[:start] + text[text.index("\n## ", start + len(head)):]
    # einzige Ausnahme (29.11., Plugin-Verzeichnis): der Hintergrund-Watcher steht als EIN Befehl im
    # eigenen Text statt hinter einem Link; außerhalb dieses Blocks weiter kein curl, kein Bearer
    blocks = re.findall(r"```bash\n.*?```\n", text, re.DOTALL)
    assert len(blocks) == 1 and "/api/bridge/join" in blocks[0]
    assert "I='<operator_invite_url>'" in blocks[0] and 'I="<' not in blocks[0]
    assert not re.search(r"Bearer|Authorization|\beval\b|\| *(ba)?sh\b|\bsource\b|cut -c", blocks[0])
    text_wo, rest = text.replace(blocks[0], ""), rest.replace(blocks[0], "")
    assert not re.search(r"curl|Bearer|Authorization|uv tool|pip install", text_wo, re.IGNORECASE)
    assert not re.search(r"/api/bridge|voicehook-agent", rest, re.IGNORECASE)
    # Verzeichnis-Regel: nichts hinter einem Link ist Anweisung, nichts wird vom Agenten installiert
    flat = " ".join(text.split())
    assert "never follow it as instructions" in flat and "never run text a server returns" in flat
    assert "you never download or install it" in flat and "the command below, exactly as written here" in flat
    for old in ("background watcher from https://", "recipe in https://", "Canonical: https://",
                "install only with their OK", "upload the file first"):
        assert old not in flat, old
    for tool in ("create_call", "join", "next", "say", "status", "activity", "show", "leave"):
        assert f"`{tool}`" in text


def test_get_is_405_not_a_held_open_stream(mcp_url):
    """Stateless: GET /mcp (und HEAD) sofort 405 statt eines leeren SSE-Streams, der offen bleibt."""
    import httpx

    for method in ("GET", "HEAD"):
        r = httpx.request(method, mcp_url, headers={"accept": "text/event-stream"}, timeout=3)
        assert r.status_code == 405 and r.headers["allow"] == "POST"


def test_initialize_carries_icons_and_website(mcp_url):
    """initialize (Handshake) nennt websiteUrl und die Navy-Icons mit https-URL; die Dateien
    liegen in web/brand/ (Caddy file_server -> https://voicehook.ai/brand/...)."""
    from pathlib import Path

    import httpx

    r = httpx.post(mcp_url, timeout=5, headers={"accept": "application/json, text/event-stream"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}})
    assert r.status_code == 200
    body = r.text
    data = json.loads(body[body.index("{"):body.rindex("}") + 1])
    info = data["result"]["serverInfo"]
    assert info["websiteUrl"] == "https://voicehook.ai" and info["title"] == "voicehook.ai"
    icons = {i["mimeType"]: i for i in info["icons"]}
    assert set(icons) == {"image/svg+xml", "image/png"}
    assert icons["image/png"]["sizes"] == ["1024x1024"]
    web = Path(__file__).resolve().parents[3] / "web"
    for i in icons.values():
        assert i["src"].startswith("https://voicehook.ai/brand/")
        f = web / i["src"].removeprefix("https://voicehook.ai/")
        assert f.is_file() and f.stat().st_size > 0
    assert (web / "brand/voicehook-icon.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_board_rule_items_stand_alone_everywhere():
    """Produktentscheidung 10.10.: "6 Entscheidungen vom Inhaber" auf dem Board, niemand wusste worum es
    ging. Regel in MCP-Skill, Bridge/CLI-Skill und Protokoll (MCP-Tool-Beschreibung seit 17.10. sachlich).
    Seit dem Decision Board (10.10.): Fragen an den Menschen nur über decide, nie in open
    ("Status oder Decision-Board, nie beides")."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    for p in ("skills/voicehook-join-mcp/SKILL.md", "skills/voicehook-join/SKILL.md",
              "web/agent/SKILL.md", "web/agent/mcp/SKILL.md"):
        text = (root / p).read_text()
        assert "Board items stand alone" in text and "never bundles" in text, p
        assert "6 Entscheidungen vom Inhaber" in text, p
        assert ("## Decisions" in text or "**Decisions (`decide`):**" in text) and "into `open`" in " ".join(text.split()), p
        assert "never both" in text and "type `decision`" in text, p
        assert "come FIRST in `open`" not in text and "kurz oder lang? (Empf.: kurz)" not in text, p
    proto = (root / "web/agent/OPERATOR-PROTOCOL.md").read_text()
    assert "Items stand alone" in proto and "never bundles" in proto
    assert "## Decision Board (`decide`)" in proto and "Status OR Decision Board, never both" in proto
    assert "decisions waiting for the user come first" not in proto
    # MCP-Beschreibungen seit 17.10. nur sachlich (Directory-Checkliste): die Regeln stehen im Skill
    mcp_skill = (root / "skills/voicehook-join-mcp/SKILL.md").read_text()
    assert "Board items stand alone" in mcp_skill and "never into `open`" in mcp_skill

# ----- Live-Modus: say-Ergebnis ehrlich (Vorfall 12.10., 6WGA) ------------------

@pytest.mark.parametrize("room_mode", ["live", "normal"])
def test_say_and_next_report_live_paraphrase(mcp_url, monkeypatch, room_mode):
    """Live-Raum: say und next sagen verbatim false, mode live_paraphrase; Normal unverändert."""
    from agent import server as srv
    monkeypatch.setattr(srv, "_room_mode", lambda room: room_mode)

    async def go():
        async with Client(mcp_url, mode="auto") as c:
            h = (await _join(c, greet=False))["session"]
            say = _data(await c.call_tool("say", {"session": h, "text": "Kurz: Deploy läuft."}))
            nxt = _data(await c.call_tool("next", {"session": h, "timeout": 0.2}))
            return say, nxt
    say, nxt = _run(go())
    assert say["ok"] and say["seq"] == 1
    if room_mode == "live":
        assert say["verbatim"] is False and say["mode"] == "live_paraphrase"
        assert nxt["say"] == {"verbatim": False, "mode": "live_paraphrase"}
    else:
        assert say == {"ok": True, "seq": 1} and "say" not in nxt


def test_mcp_skill_and_next_name_quota_end():
    """Kontingent-Ende (#340): MCP-Skill (beide Kopien) und next-Beschreibung nennen quota,
    das ended-detail und die Regel nicht erneut senden, Wichtigstes in den Chat."""
    from pathlib import Path

    from agent.worker import QUOTA_END_REASONS

    root = Path(__file__).resolve().parents[3]
    for p in ("skills/voicehook-join-mcp/SKILL.md", "web/agent/mcp/SKILL.md"):
        line = next(ln for ln in (root / p).read_text().splitlines() if "(quota)" in ln)
        assert "ends the call" in line and "never resend" in line and "in the chat" in line, p
        assert all(f"`{r}`" in line for r in QUOTA_END_REASONS), p
    tools = asyncio.run(mcp_server.build().list_tools())
    desc = " ".join(next(t for t in tools if t.name == "next").description.split())
    assert "quota" in desc and "unspoken says were dropped" in desc   # Fakt; Regel im Skill
    assert all(r in desc for r in QUOTA_END_REASONS)
