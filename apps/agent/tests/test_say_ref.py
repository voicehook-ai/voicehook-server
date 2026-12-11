"""Bezug einer Aussage auf Karte/Entscheidung (sayref.py, Produktentscheidung 28.10.2026): say mit `ref`
(Bridge/MCP/CLI-Paket), Prüfung im Worker, transcript.live phase=ref/ref_end beim Sprechbeginn und
-ende, Deltas Werkzeug show_ref. Jeder Test hat eine Positivkontrolle (gültiger Bezug kommt an)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import cardctx, sayref
from agent.tests.test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  Fixtures

CID = "0123456789abcdef"


def _item(n: int = 3, did: str = "d1a2b3c4", state: str = "open") -> SimpleNamespace:
    return SimpleNamespace(id=did, number=n, state=state)


# ----- sayref: normalisieren und prüfen ------------------------------------------------------- #
def test_normalize_forms():
    assert sayref.normalize({"kind": "card", "id": CID}) == {"kind": "card", "id": CID}
    assert sayref.normalize(f"card:{CID}") == {"kind": "card", "id": CID}
    assert sayref.normalize({"kind": "decision", "n": 3}) == {"kind": "decision", "n": 3}
    assert sayref.normalize({"kind": "decision", "number": "3"}) == {"kind": "decision", "n": 3}
    assert sayref.normalize("decision:3") == {"kind": "decision", "n": 3}
    assert sayref.normalize("decision:#3") == {"kind": "decision", "n": 3}
    assert sayref.normalize("#3") == {"kind": "decision", "n": 3}
    assert sayref.normalize({"kind": "decision", "id": "d1a2b3c4"}) == {"kind": "decision", "id": "d1a2b3c4"}


@pytest.mark.parametrize("bad", [None, "", 3, [], {}, {"kind": "window", "id": "x"}, {"kind": "card"},
                                 {"kind": "card", "id": 'a"]x'}, {"kind": "card", "id": "x" * 65},
                                 {"kind": "decision", "n": 0}, {"kind": "decision", "n": True},
                                 {"kind": "decision"}, "card:", "decision:abc def", "foo:1"])
def test_normalize_rejects(bad):
    assert sayref.normalize(bad) is None


def test_resolve_checks_existence():
    items = [_item(3), _item(4, "d9", "expired"), _item(5, "d5", "decided")]
    known = lambda cid: cid == CID  # noqa: E731
    assert sayref.resolve({"kind": "card", "id": CID}, known, items) == {"kind": "card", "id": CID}   # Positivkontrolle
    assert sayref.resolve({"kind": "card", "id": "ffff"}, known, items) is None
    assert sayref.resolve("decision:3", known, items) == {"kind": "decision", "id": "d1a2b3c4", "n": 3}
    assert sayref.resolve({"kind": "decision", "id": "d5"}, known, items) == {"kind": "decision", "id": "d5", "n": 5}
    assert sayref.resolve("decision:4", known, items) is None      # abgelaufen
    assert sayref.resolve("decision:9", known, items) is None      # gibt es nicht
    assert sayref.resolve("decision:3", known, []) is None

    def boom(_):
        raise RuntimeError("x")
    assert sayref.resolve({"kind": "card", "id": CID}, boom, []) is None


# ----- Bridge / REST --------------------------------------------------------------------------- #
def _last_say() -> dict:
    return [p for t, p in FakeRoom.instances[-1].local_participant.published if t == "operator.say"][-1]


def test_rest_say_carries_ref(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/say", headers=_h(j["session"]),
                    json={"text": "Das ist die Frage.", "ref": {"kind": "decision", "n": 2}})
    assert r.status_code == 200 and r.json()["ref"] == {"kind": "decision", "n": 2}
    assert _last_say()["ref"] == {"kind": "decision", "n": 2}
    r = client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "Siehe Karte.", "ref": f"card:{CID}"})
    assert r.status_code == 200 and _last_say()["ref"] == {"kind": "card", "id": CID}


def test_rest_say_without_ref_unchanged_and_invalid_ref_400(client):  # noqa: F811
    j = _join(client)
    assert client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "Hallo"}).status_code == 200
    assert "ref" not in _last_say()
    n = len(FakeRoom.instances[-1].local_participant.published)
    r = client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "Hallo 2", "ref": "window:log"})
    assert r.status_code == 400 and r.json()["error"] == "invalid"
    assert len(FakeRoom.instances[-1].local_participant.published) == n    # nichts gesendet


def test_mcp_say_tool_has_ref_param():
    from agent import mcp_server

    src = Path(mcp_server.__file__).read_text(encoding="utf-8")
    assert 'ref: Annotated[str | None' in src and "ref=ref" in src


# ----- Worker: transcript.live phase ref / ref_end -------------------------------------------- #
class _Emitter:
    def __init__(self):
        self.handlers = {}

    def on(self, event, fn=None):
        if fn is None:
            return lambda f: self.on(event, f)
        self.handlers.setdefault(event, []).append(fn)
        return fn

    def emit(self, event, ev):
        for fn in self.handlers.get(event, []):
            fn(ev)


@dataclass
class _P:
    topic: str
    data: bytes


def _boot(monkeypatch, *, decisions=()):  # noqa: ANN001, ANN202
    import agent.worker as w
    from agent import freetier

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    freetier.register_room("r1", "normal", [], exempt=True)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    session.current_speech = None
    cbs: list = []
    op = SimpleNamespace(id="speech_op1", interrupted=False, done=lambda: False,
                         add_done_callback=lambda f: cbs.append(f))
    own = SimpleNamespace(id="speech_own", interrupted=False, done=lambda: False,
                          add_done_callback=lambda f: cbs.append(f))
    session.say = MagicMock(return_value=op)
    session.interrupt = MagicMock()
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    got: dict = {}
    real = w.build_relay_handlers

    def _cap(*a, **kw):
        got["h"] = real(*a, **kw)
        return got["h"]
    monkeypatch.setattr(w, "build_relay_handlers", _cap)
    real_agent = w.RelayAgent

    def _agent(*a, **kw):
        got["agent"] = real_agent(*a, **kw)
        return got["agent"]
    monkeypatch.setattr(w, "RelayAgent", _agent)
    room = _Emitter()
    room.name = "r1"
    room.remote_participants = {}
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())
    got["decisions"] = decisions
    return w, session, got, op, own, cbs, room, ctx


async def _start(w, ctx, got) -> None:  # noqa: ANN001
    """Worker starten, danach das Entscheidungs-Board des Tests setzen (der Worker setzt seins selbst)."""
    await w.entrypoint(ctx)
    got["h"].set_decision_board(lambda: list(got["decisions"]))


def _live(room) -> list[dict]:
    return [json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "transcript.live"]


def _say(text: str, **kw) -> _P:  # noqa: ANN003
    return _P("operator.say", json.dumps({"text": text, **kw}).encode())


def _card_pkt(cid: str = CID) -> bytes:
    return json.dumps({"id": cid, "seq": 1, "kind": "text", "title": "Plan", "text": "Schritt 1"}).encode()


def test_worker_publishes_ref_from_start_to_end(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        got["h"].on_card("cli-1", _card_pkt())
        await got["h"].on_say(_say("Hier steht der Plan.", ref={"kind": "card", "id": CID}))
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        await asyncio.sleep(0)
        for f in list(cbs):
            f(op)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(go())
    live = _live(room)
    refs = [p for p in live if p["phase"] in ("ref", "ref_end")]
    assert refs == [
        {"phase": "ref", "role": "operator", "id": "speech_op1", "ref": {"kind": "card", "id": CID}},
        {"phase": "ref_end", "role": "operator", "id": "speech_op1", "interrupted": False},
    ]
    assert any(p["phase"] == "start" for p in live)   # Text-Start bleibt wie bisher


def test_worker_decision_ref_resolved_to_id_and_number_and_interrupt_flag(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        await got["h"].on_say(_say("Zur Frage drei.", ref="decision:3"))
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        op.interrupted = True
        for f in list(cbs):
            f(op)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(go())
    refs = [p for p in _live(room) if p["phase"] in ("ref", "ref_end")]
    assert refs[0]["ref"] == {"kind": "decision", "id": "d1a2b3c4", "n": 3}
    assert refs[1] == {"phase": "ref_end", "role": "operator", "id": "speech_op1", "interrupted": True}


@pytest.mark.parametrize("ref", [{"kind": "card", "id": "deadbeefdeadbeef"}, "decision:99", "window:log", 5])
def test_worker_ignores_unknown_ref_but_speaks(monkeypatch, ref):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        got["h"].on_card("cli-1", _card_pkt())
        await got["h"].on_say(_say("Unbekannter Bezug.", ref=ref))
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        for f in list(cbs):
            f(op)
        await asyncio.sleep(0)

    asyncio.run(go())
    live = _live(room)
    assert not [p for p in live if p["phase"] in ("ref", "ref_end")]
    assert [p["phase"] for p in live].count("start") == 1            # Aussage selbst läuft
    session.say.assert_called_once()


def test_worker_removed_card_drops_ref_at_speech_start(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch)

    async def go():
        await _start(w, ctx, got)
        got["h"].on_card("cli-1", _card_pkt())
        await got["h"].on_say(_say("Siehe Karte.", ref=f"card:{CID}"))
        got["h"].on_card("cli-1", json.dumps({"id": CID, "remove": True}).encode())   # inzwischen weg
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        await asyncio.sleep(0)

    asyncio.run(go())
    assert not [p for p in _live(room) if p["phase"] == "ref"]


def test_delta_show_ref_binds_to_next_own_answer_only(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        agent = got["agent"]
        assert "That does not exist" in agent.operator_show_ref({"kind": "decision", "n": 9})   # unbekannt: ignoriert
        assert agent.ref_pending is None
        assert "Shown" in agent.operator_show_ref({"kind": "decision", "n": 3})                # Positivkontrolle
        assert agent.ref_pending == {"kind": "decision", "id": "d1a2b3c4", "n": 3}
        session.current_speech = own
        session.emit("agent_state_changed", SimpleNamespace(old_state="thinking", new_state="speaking"))
        assert agent.ref_pending is None
        for f in list(cbs):
            f(own)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        # kein Bezug mehr für die nächste Antwort
        own2 = SimpleNamespace(id="speech_own2", interrupted=False, done=lambda: False, add_done_callback=lambda f: None)
        session.current_speech = own2
        session.emit("agent_state_changed", SimpleNamespace(old_state="thinking", new_state="speaking"))
        await asyncio.sleep(0)

    asyncio.run(go())
    refs = [p for p in _live(room) if p["phase"] in ("ref", "ref_end")]
    assert refs == [
        {"phase": "ref", "role": "agent", "id": "speech_own", "ref": {"kind": "decision", "id": "d1a2b3c4", "n": 3}},
        {"phase": "ref_end", "role": "agent", "id": "speech_own", "interrupted": False},
    ]


def test_delta_pending_ref_dropped_when_no_answer_follows(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        got["agent"].operator_show_ref({"kind": "decision", "n": 3})
        assert got["agent"].ref_pending is not None
        session.emit("agent_state_changed", SimpleNamespace(old_state="thinking", new_state="listening"))
        assert got["agent"].ref_pending is None

    asyncio.run(go())


def test_operator_speech_does_not_consume_deltas_pending_ref(monkeypatch):
    w, session, got, op, own, cbs, room, ctx = _boot(monkeypatch, decisions=[_item(3)])

    async def go():
        await _start(w, ctx, got)
        got["agent"].operator_show_ref({"kind": "decision", "n": 3})
        await got["h"].on_say(_say("Ein anderer Agent spricht."))
        session.current_speech = op
        session.emit("agent_state_changed", SimpleNamespace(old_state="listening", new_state="speaking"))
        assert got["agent"].ref_pending is not None

    asyncio.run(go())
    assert not [p for p in _live(room) if p["phase"] == "ref"]


# ----- Deltas Werkzeug und Karten-Id im Prompt ------------------------------------------------ #
def test_delta_tool_show_ref_registered_and_calls_agent():
    from agent import delta_tools

    holder: dict = {}
    tools = delta_tools.make_tools(holder, kanban=False)
    names = [delta_tools.tool_name(t) for t in tools]
    assert "show_ref" in names and names.index("ui") < names.index("show_ref")
    tool = tools[names.index("show_ref")]
    seen = []
    holder["agent"] = SimpleNamespace(operator_show_ref=lambda raw: seen.append(raw) or "ok")
    fn = getattr(tool, "_func", None) or tool
    out = asyncio.run(fn(kind="decision", number=4)) if callable(fn) else None
    assert out == "ok" and seen == [{"kind": "decision", "n": 4}]
    asyncio.run(fn(kind="card", card=CID))
    assert seen[-1] == {"kind": "card", "id": CID}
    assert "show_ref" not in delta_tools.DECISION_TOOLS     # immer gebunden, nicht nur bei offener Karte


def test_card_block_lists_id_for_show_ref():
    ctxs = cardctx.CardContexts()
    ctxs.note(CID, "Umsatz", "image", "Nord 1,2 | Süd 0,8", None)
    ctxs.note("aaaa", "ohne", "text", "", None)
    block = ctxs.block(en=False)
    assert f'image "Umsatz" (id {CID}):' in block and "Nord 1,2" in block    # Positivkontrolle
    assert "aaaa" not in block                                               # ohne Kontext weiter nicht im Prompt
