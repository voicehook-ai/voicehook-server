"""Decision Board über REST (/api/bridge/decide) und MCP (Tool decide): Anfrage per RPC an
den Worker (hier ein echter decisions.Hub hinter einer Attrappe), Ergebnis als
`next`-Ereignis type decision nur beim Anleger. LiveKit gemockt (FakeRoom aus test_bridge)."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from mcp import Client

from agent import bridge, decisions
from agent.decisions import Hub

from .test_bridge import (  # noqa: F401, F811  (_env autouse, client/live_server Fixtures)
    ROOM,
    FakePacket,
    FakePart,
    FakeRoom,
    _env,
    _h,
    _join,
    client,
    live_server,
)
from .test_mcp_server import _data, _invite_url


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


class WorkerSim:
    """Delta als RPC-Gegenstelle: ein Hub, dessen Teilnehmer die Bridge-Sessions sind;
    Pakete an Identitäten landen als data_received in deren FakeRoom."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, list[str]]] = []
        self.humans = {"host-user": SimpleNamespace(identity="host-user", name="Inhaber",
                                                    attributes={}, kind=0)}
        lp = SimpleNamespace(identity="voice-ai-1", publish_data=self._publish)
        self.room = SimpleNamespace(local_participant=lp, remote_participants=_Peers(self))
        self.hub = Hub(self.room, is_human=lambda p: not (p.attributes or {}).get("vh.role"),
                       is_operator=lambda p: (p.attributes or {}).get("vh.role") == "agent",
                       human_label=lambda p: p.name, agent_label=lambda p: p.attributes.get("vh.name", ""))

    async def _publish(self, payload: bytes, topic: str = "", reliable: bool = True,
                       destination_identities: list[str] | None = None) -> None:
        obj = json.loads(payload.decode())
        self.sent.append((topic, obj, list(destination_identities or [])))
        for s in bridge.REGISTRY.active():
            if s.identity in (destination_identities or []):
                s.room.emit("data_received", FakePacket(topic, obj, "voice-ai-1"))

    async def rpc(self, caller: str, method: str, payload: str) -> str:
        assert method == decisions.RPC_METHOD
        return await self.hub.rpc(SimpleNamespace(caller_identity=caller, payload=payload))


class _Peers(dict):
    def __init__(self, w: WorkerSim) -> None:
        super().__init__()
        self.w = w

    def _all(self) -> dict:
        out = dict(self.w.humans)
        for s in bridge.REGISTRY.active():
            out[s.identity] = SimpleNamespace(identity=s.identity, name=s.identity, kind=0,
                                              attributes={"vh.role": "agent", "vh.name": s.identity.split("-")[0]})
        return out

    def get(self, k, d=None):  # noqa: ANN001
        return self._all().get(k, d)

    def values(self):
        return self._all().values()


@pytest.fixture
def worker(monkeypatch):
    w = WorkerSim()

    def factory() -> FakeRoom:
        room = FakeRoom()

        async def perform_rpc(*, destination_identity: str, method: str, payload: str,
                              response_timeout: float = 10.0) -> str:
            assert destination_identity == "voice-ai-1"
            me = next(s.identity for s in bridge.REGISTRY.sessions.values() if s.room is room)
            return await w.rpc(me, method, payload)
        room.local_participant.perform_rpc = perform_rpc
        return room
    monkeypatch.setattr(bridge, "ROOM_FACTORY", factory)
    return w


def _vote(w: WorkerSim, s: bridge.Session, did: str, verdict: str, option=None) -> None:  # noqa: ANN001
    pkt = SimpleNamespace(participant=w.humans["host-user"],
                          data=json.dumps({"id": did, "verdict": verdict, "option": option}).encode())
    s.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(w.hub.on_vote(pkt)))


def test_rest_decide_create_change_delete_and_event_only_for_creator(client, worker):  # noqa: F811
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    b = _join(client, name="Claude", identity="claude-bridge")["session"]
    r = client.post("/api/bridge/decide", headers=_h(a),
                    json={"question": "Kurz oder lang?", "options": ["kurz", "lang"], "recommend": 0})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one.pop("warnings")  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert one == {"ok": True, "id": one["id"], "number": 1, "rev": 1}
    two = client.post("/api/bridge/decide", headers=_h(a), json={"question": "Ohne Optionen?"}).json()
    three = client.post("/api/bridge/decide", headers=_h(b), json={"question": "Deploy?"}).json()
    assert (two["number"], three["number"]) == (2, 3)
    # fremde Identity: 403; zu lang: 422 ohne Kürzung; unbekannt: 404
    r = client.post("/api/bridge/decide", headers=_h(b), json={"id": one["id"], "delete": True})
    assert r.status_code == 403
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "x" * 161})
    assert r.status_code == 422 and "max 160 characters (got 161)" in r.json()["detail"]
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "q", "options": ["a", "b" * 41]})
    assert r.status_code == 422 and "options[1]: max 40 characters (got 41)" in r.json()["detail"]
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "q", "options": ["a", "b", "c", "d"]})
    assert r.status_code == 422 and "2-3 entries (got 4)" in r.json()["detail"]
    r = client.post("/api/bridge/decide", headers=_h(a), json={"id": "d12345678", "question": "x"})
    assert r.status_code == 404
    r = client.post("/api/bridge/decide", headers=_h(a), json={"id": two["id"], "question": "Doch ohne?"})
    assert r.status_code == 200 and r.json()["number"] == 2
    r = client.post("/api/bridge/decide", headers=_h(a), json={"id": two["id"], "delete": True})
    assert r.json() == {"ok": True, "id": two["id"], "number": 2, "deleted": True}
    sa = bridge.REGISTRY.get(a)
    _vote(worker, sa, one["id"], "option", 1)
    n = client.get("/api/bridge/next?timeout=3", headers=_h(a)).json()
    assert {k: n[k] for k in ("type", "id", "number", "verdict", "option", "by")} == {
        "type": "decision", "id": one["id"], "number": 1, "verdict": "option", "option": 1, "by": "Inhaber"}
    nb = client.get("/api/bridge/next?timeout=0.3", headers=_h(b)).json()
    assert nb["type"] == "timeout"                                     # anderer Agent nicht geweckt
    # Mensch ändert innerhalb 10 s -> zweites Ereignis mit changed
    _vote(worker, sa, one["id"], "option", 0)
    n2 = client.get("/api/bridge/next?timeout=3", headers=_h(a)).json()
    assert n2["type"] == "decision" and n2["verdict"] == "option" and n2["option"] == 0 and n2["changed"] is True
    assert "text" not in n2
    r = client.post("/api/bridge/decide", headers=_h(a), json={"id": one["id"], "question": "x"})
    assert r.status_code == 409


def test_rest_decide_without_voicebot_is_503(client, worker):  # noqa: F811
    FakeRoom.peers = [FakePart("host-user", kind=0)]
    a = _join(client, name="dev2")["session"]
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "Kurz?"})
    assert r.status_code == 503 and "voicebot" in r.json()["detail"]


def test_rest_decide_no_open_limit_and_dedupe(client, worker):  # noqa: F811
    """Keine Zahlengrenze (23.10.): 12 verschiedene Fragen gehen durch, dieselbe Frage nochmal
    bleibt dieselbe Karte (merged)."""
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    monkey = bridge.SEND_LIMIT
    bridge.SEND_LIMIT = 100
    try:
        nums = set()
        for i in range(12):
            r = client.post("/api/bridge/decide", headers=_h(a), json={"question": f"q{i}?"})
            assert r.status_code == 200
            nums.add(r.json()["number"])
        assert len(nums) == 12
        r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "q3?"})
        assert r.status_code == 200 and r.json().get("merged") is True and r.json()["number"] in nums
    finally:
        bridge.SEND_LIMIT = monkey


def test_rest_decide_logs_no_content(client, worker, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    q = "Soll Projekt Flamingo heute live?"
    client.post("/api/bridge/decide", headers=_h(a), json={"question": q, "options": ["Pelikan", "Reiher"]})
    client.post("/api/bridge/decide", headers=_h(a), json={"question": q * 10})
    assert "[decide]" in caplog.text
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    for s in ("Flamingo", "Pelikan", "Reiher"):
        assert s not in text


def test_mcp_decide_tool_and_next_event(live_server, worker, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    url = f"{live_server}/mcp"

    async def go():
        async with Client(url, mode="legacy") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(ROOM), "label": "dev2",
                                                 "model": "claude-opus-5-5"}))
            h = j["session"]
            made = _data(await c.call_tool("decide", {"session": h, "question": "Kurz?",
                                                      "options": ["kurz", "lang"], "recommend": 1}))
            bad = _data(await c.call_tool("decide", {"session": h, "question": "x" * 200}))
            s = bridge.REGISTRY.get(h)
            _vote(worker, s, made["id"], "option", 1)
            ev = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            gone = _data(await c.call_tool("decide", {"session": h, "id": made["id"], "delete": True}))
            return tools, made, bad, ev, gone
    tools, made, bad, ev, gone = asyncio.run(go())
    t = tools["decide"]
    assert t.title and "decision" in t.description and "next" in t.description
    a = t.annotations
    # destructive: delete entfernt eine Entscheidung (Directory-Checkliste 17.10.)
    assert (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint) == (False, True, False, True)
    assert t.input_schema["required"] == ["session"]
    assert set(t.input_schema["properties"]) == {"session", "question", "options", "recommend", "id", "delete", "context", "faq",
                                                  "no_question",  # question_check.py
                                                  "card_type", "title", "summary", "evidence", "live", "ask",  # Kartentyp done
                                                  "ttl_s",  # Board-Hygiene
                                                  "goal"}  # Ziele (goals.py)
    made.pop("warnings")  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert made == {"id": made["id"], "number": 1, "rev": 1}
    assert "422: question: max 160 characters (got 200)" in bad["_error"]
    assert ev["type"] == "decision" and ev["number"] == 1 and ev["verdict"] == "option" and ev["option"] == 1
    assert ev["by"] == "Inhaber"
    # entschieden: Anleger blendet die Karte aus, ok statt 409 (Board-Hygiene 26.10.), bleibt im Verlauf
    assert gone.get("deleted") and gone.get("hidden") and "_error" not in gone


def test_rest_decide_retries_while_voicebot_does_not_know_us_yet(client, worker, monkeypatch):  # noqa: F811
    """decide direkt nach join: Delta kennt den Aufrufer noch nicht (425, ohne Wirkung), die
    Brücke fragt kurz neu, statt einen Fehler zu melden (E2E 10.10.)."""
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    calls = {"n": 0}
    real = worker.rpc

    async def flaky(caller: str, method: str, payload: str) -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            return await worker.hub.rpc(SimpleNamespace(caller_identity="unknown-yet", payload=payload))
        return await real(caller, method, payload)
    monkeypatch.setattr(worker, "rpc", flaky)
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "Kurz?"})
    assert r.status_code == 200 and r.json()["number"] == 1 and calls["n"] == 3
    assert len(worker.hub.board.items) == 1                       # 425 hatte keine Wirkung
    monkeypatch.setattr(bridge, "DECIDE_READY_S", 0.3)
    monkeypatch.setattr(worker, "rpc", lambda c, m, p: worker.hub.rpc(
        SimpleNamespace(caller_identity="unknown-yet", payload=p)))
    r = client.post("/api/bridge/decide", headers=_h(a), json={"question": "Noch eine?"})
    assert r.status_code == 503 and "not ready" in r.json()["detail"]


def test_join_context_lists_decide_and_states_the_rule():
    """decide steht automatisch in context.functions (Bridge-Routen, MCP-Registry), die
    Instruktionen sagen "Status oder Decision-Board, nie beides" und (19.10.) "immer decide, nie
    nur say"; die CLI hat kein decide."""
    from agent import context

    assert "decide" in context.bridge_functions()
    b = context.block(lang="en", mode="normal", surface="http")
    assert "decide" in b["functions"] and "ALWAYS goes to decide" in b["instructions"]
    assert "never only say, never into the status board" in b["instructions"]
    d = context.block(lang="de", mode="normal", surface="http")
    assert "IMMER in decide" in d["instructions"] and "nie nur say, nie ins Statusboard" in d["instructions"]
    cli = context.block(lang="en", mode="normal", surface="cli")
    assert "decide" not in cli["functions"] and "Decision Board" not in cli["instructions"]


def test_info_alias_equals_get_status(client, worker):  # noqa: F811
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    i = client.get("/api/bridge/info", headers=_h(a)).json()
    st = client.get("/api/bridge/status", headers=_h(a)).json()
    for k in ("idle_s",):
        i.pop(k), st.pop(k)
    assert i == st and i["type"] == "status" and "peers" in i
    from agent import context

    assert "info" in context.bridge_functions()


def test_show_accepts_svg_as_base64():
    import base64

    from agent import cards

    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>\n'
    data, ctype = cards.sniff_image(base64.b64encode(svg).decode())
    assert ctype == "image/svg+xml" and data == svg
    import pytest as _pt

    with _pt.raises(ValueError, match="svg max"):
        cards.sniff_image(base64.b64encode(b"<svg " + b"x" * (cards.SVG_MAX + 10) + b">").decode())
    with _pt.raises(ValueError):
        cards.sniff_image(base64.b64encode(b"<html><script>1</script></html>").decode())


def test_board_right_after_join_is_repeated_once(client, monkeypatch):  # noqa: F811
    """curl-Quickstart: status/activity direkt nach dem Join kommen beim Browser oft vor dem
    Teilnehmer an und gingen verloren (E2E 10.10.); die Brücke wiederholt sie einmal.
    Die Wiederholung wartet auf `release` statt auf die Uhr (CI unter Last 22.10.: das
    0,3-s-Fenster lief ab, bevor der zweite Status ankam -> "erst" doppelt)."""
    import asyncio as _aio
    import threading
    import time as _t

    monkeypatch.setattr(bridge, "EARLY_REPEAT_S", 0.3)
    release = threading.Event()

    async def _held(_delay: float) -> None:
        while not release.is_set():
            await _aio.sleep(0.01)

    monkeypatch.setattr(bridge, "_early_wait", _held)

    def _boards() -> list[str]:
        return [p["doing"] for t, p in FakeRoom.instances[-1].local_participant.published
                if t == "operator.status"]

    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    s = next(iter(bridge.REGISTRY.sessions.values()))
    s.created = _t.monotonic() + 3600   # Fenster bleibt für beide Status offen, egal wie langsam
    client.post("/api/bridge/status", headers=_h(a), json={"doing": "erst"})
    client.post("/api/bridge/status", headers=_h(a), json={"doing": "baut den Fix"})
    assert _boards() == ["erst", "baut den Fix"]                      # Wiederholung wartet noch
    s.created = _t.monotonic() - 1.0    # Fenster vorbei
    release.set()
    deadline = _t.monotonic() + 10
    while len(_boards()) < 3 and _t.monotonic() < deadline:
        _t.sleep(0.01)
    assert _boards() == ["erst", "baut den Fix", "baut den Fix"]      # neuester Stand einmal wiederholt
    client.post("/api/bridge/status", headers=_h(a), json={"doing": "später"})
    _t.sleep(0.2)
    boards = _boards()
    assert boards[-1] == "später" and boards.count("später") == 1      # nach dem Fenster keine Wiederholung


def test_every_decision_question_goes_to_decide_everywhere():
    """Produktentscheidung 19.10.: Ja/Nein- und A/B-Fragen landeten nur per say und in status.open. Regel in
    allen ausgelieferten Skills und im Protokoll: IMMER decide plus kurzes say, nie nur say."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    files = ("skills/voicehook-join/SKILL.md", "skills/voicehook-join-mcp/SKILL.md",
             "skills/voicehook-join/REFERENCE.md", "skills/voicehook-join/MULTI-AGENT.md",
             "web/agent/SKILL.md", "web/agent/mcp/SKILL.md", "web/agent/REFERENCE.md",
             "web/agent/MULTI-AGENT.md", "web/agent/OPERATOR-PROTOCOL.md")
    for p in files:
        text = " ".join((root / p).read_text().split())
        assert "never only `say`" in text, p
        assert "approval" in text and "yes/no, A/B" in text, p
    old = "Open questions for the human: `decide` (Decision Board), never into `open`."
    assert "never only `say`" not in old  # Positivkontrolle: alter Wortlaut faellt durch
