"""Gesprächsregeln und Fakten für Delta (deltanotes.py, Produktentscheidung 21.10.2026): der Operator gibt
Delta im Call stehende Regeln und Fakten, still, am Ende seines Kontexts, ab dem nächsten Turn.

Positivkontrolle: Regel steht in den Instruktionen, nach dem Entfernen nicht mehr; Deckel und
Länge 422; Neustart des Workers bringt den Stand zurück; nur Operatoren, nie Helfer."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import bridge, callstate, deltanotes, solo
from agent import decisions as dm
from agent import lang as call_lang
from agent import worker as worker_mod
from agent.boardcache import BoardCache
from agent.core import CORE_ANCHOR
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

from .test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  (Fixtures)
from .test_callstate_restart import OP, ROOM_W, _hub, _Room, _settle
from .test_decide_bridge import WorkerSim, _multi_agent_opt_out  # noqa: F401  (autouse)

RULE = "Sprich den Kunden immer mit Sie an"
NOTE = "Der Release von Projekt Kolibri ist am Freitag"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    yield
    solo.reset()


def _is_op(p) -> bool:  # noqa: ANN001
    return (getattr(p, "attributes", None) or {}).get("vh.role") == "agent"


# ---- Store / Hub ---------------------------------------------------------------------- #
def test_add_list_rm_and_persist_hook_passed_through():
    st = deltanotes.Store(clock=lambda: 5.0)
    a = st.apply({"kind": "rule", "op": "add", "text": f"  {RULE}\n "})
    assert a["id"].startswith("r") and a["count"] == 1 and a["max"] == 20
    assert a["items"] == [{"id": a["id"], "number": 1, "text": RULE, "at": 5.0}]
    b = st.apply({"kind": "note", "op": "add", "text": NOTE, "persist": True})
    assert b["id"].startswith("n") and b["items"][0]["persist"] is True and b["max"] == 30
    assert st.apply({"kind": "rule", "op": "list"})["count"] == 1
    r = st.apply({"kind": "rule", "op": "rm", "id": a["id"]})
    assert r["count"] == 0 and r["id"] == a["id"]
    with pytest.raises(deltanotes.NotesError) as e:
        st.apply({"kind": "rule", "op": "rm", "id": a["id"]})
    assert e.value.status == 404


def test_caps_and_length_are_422_never_cut():
    st = deltanotes.Store()
    for i in range(20):
        st.apply({"kind": "rule", "op": "add", "text": f"Regel {i}"})
    with pytest.raises(deltanotes.NotesError) as e:
        st.apply({"kind": "rule", "op": "add", "text": "eine zu viel"})
    assert e.value.status == 422 and "max 20" in e.value.detail
    for i in range(30):
        st.apply({"kind": "note", "op": "add", "text": f"Fakt {i}"})
    with pytest.raises(deltanotes.NotesError) as e:
        st.apply({"kind": "note", "op": "add", "text": "einer zu viel"})
    assert e.value.status == 422 and "max 30" in e.value.detail
    st2 = deltanotes.Store()
    assert st2.apply({"kind": "note", "op": "add", "text": "x" * 300})["count"] == 1   # Grenze genau
    with pytest.raises(deltanotes.NotesError) as e:
        st2.apply({"kind": "note", "op": "add", "text": "x" * 301})
    assert e.value.status == 422 and "max 300 characters (got 301)" in e.value.detail
    for bad in ({"kind": "x", "op": "add", "text": "a"}, {"kind": "rule", "op": "set"},
                {"kind": "rule", "op": "add", "text": "   "}, {"kind": "rule", "op": "rm", "id": "zz"}):
        with pytest.raises(deltanotes.NotesError) as e:
            st2.apply(bad)
        assert e.value.status == 422


def test_rpc_only_operators_never_helpers_and_no_content_in_log(caplog):
    caplog.set_level(logging.DEBUG)
    room = _Room()
    hub = deltanotes.Hub(room, is_operator=_is_op)

    def call(caller, **req):  # noqa: ANN001, ANN202
        return json.loads(asyncio.run(hub.rpc(SimpleNamespace(caller_identity=caller, payload=json.dumps(req)))))

    ok = call(OP, kind="rule", op="add", text=RULE)
    assert ok["ok"] is True and ok["count"] == 1                    # Positivkontrolle: Operator darf
    assert call("host-user", kind="rule", op="add", text="x")["status"] == 403   # Mensch nicht
    assert call("unknown-1", kind="rule", op="list")["status"] == 425            # noch unbekannt
    h = call(OP, kind="note", op="add", text=NOTE, sender="Mac: Produkt To-dos")      # Helfer über den Relay
    assert h["status"] == 403
    assert hub.store.listing("note") == []
    assert "[delta-notes]" in caplog.text
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert "Kunden" not in text and "Kolibri" not in text


# ---- Deltas Kontext ------------------------------------------------------------------- #
class _Agent(RelayAgent):
    chat_ctx = None


def _handlers(store, *, live: bool = False, state: str = "listening"):  # noqa: ANN001
    session = MagicMock()
    session.agent_state, session.user_state = state, "listening"
    agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0, live=live)
    b = dm.Board()
    h.set_decisions(lambda: [])
    h.set_decision_board(lambda: b.ordered())
    h.set_delta_notes(store.block)
    return session, agent, h


def _last(agent) -> str:  # noqa: ANN001
    return agent.update_instructions.await_args.args[0]


def test_rule_and_fact_in_instructions_at_the_end_then_gone_after_rm():
    async def go():
        store = deltanotes.Store()
        session, agent, h = _handlers(store)
        await h.on_agent_presence(True, "Claude")
        before = _last(agent)
        r = store.apply({"kind": "rule", "op": "add", "text": RULE})
        store.apply({"kind": "note", "op": "add", "text": NOTE})
        await h.delta_notes_changed()
        with_notes = _last(agent)
        store.apply({"kind": "rule", "op": "rm", "id": r["id"]})
        await h.delta_notes_changed()
        return session, before, with_notes, _last(agent)

    session, before, with_notes, after = asyncio.run(go())
    assert RULE not in before
    assert f"(1) {RULE}" in with_notes and f"(1) {NOTE}" in with_notes          # Positivkontrolle
    assert with_notes.index(deltanotes.RULES_HEAD) > with_notes.index("Du bist Delta")  # nicht vorne
    assert with_notes.rstrip().endswith(CORE_ANCHOR)                          # Anker bleibt zuletzt
    tail = with_notes[with_notes.index(deltanotes.RULES_HEAD):]
    assert tail.replace(CORE_ANCHOR, "").count("\n\n") <= 2                   # nur Regeln, Fakten, Anker
    assert RULE not in after and NOTE in after
    session.generate_reply.assert_not_called()                                # still: nie gesprochen


def test_change_during_generation_waits_for_context_tick():
    async def go():
        store = deltanotes.Store()
        session, agent, h = _handlers(store)
        await h.on_agent_presence(True, "Claude")
        n = agent.update_instructions.await_count
        session.agent_state = "speaking"
        store.apply({"kind": "rule", "op": "add", "text": RULE})
        await h.delta_notes_changed()
        assert agent.update_instructions.await_count == n                    # nicht unterbrochen
        session.agent_state = "listening"
        h.context_tick()
        for _ in range(5):
            await asyncio.sleep(0)
        return _last(agent)

    assert RULE in asyncio.run(go())


def test_live_silent_turn_with_fixed_place():
    turns = []

    class _Ctx:
        items: list = []

        def copy(self):
            return self

        def add_message(self, role, content, id=None):  # noqa: A002
            assert role == "user"
            turns.append((id, content))

    async def go():
        store = deltanotes.Store()
        session, agent, h = _handlers(store, live=True)
        agent.chat_ctx = _Ctx()
        agent.update_chat_ctx = AsyncMock()
        await h.on_agent_presence(True, "Claude")
        assert not [i for i, _c in turns if i and i.startswith("vh-deltanotes-")]  # nie ein leerer Turn
        store.apply({"kind": "note", "op": "add", "text": NOTE})
        await h.delta_notes_changed()
        return session

    session = asyncio.run(go())
    notes = [c for i, c in turns if i and i.startswith("vh-deltanotes-")]
    assert notes and NOTE in notes[-1] and "Nicht vorlesen, nicht darauf antworten." in notes[-1]
    session.generate_reply.assert_not_called()


def test_prompt_heads_are_in_the_leak_corpus():
    from agent.promptleak import leaks_prompt, prompt_corpus

    corpus = prompt_corpus()
    assert leaks_prompt(deltanotes.RULES_HEAD, corpus)
    assert not leaks_prompt(NOTE, corpus)    # Inhalte darf Delta sagen (Positivkontrolle)


# ---- Neustart / Handover -------------------------------------------------------------- #
def test_notes_survive_worker_restart():
    async def run() -> None:
        room = _Room()
        st = deltanotes.Store()
        sv = callstate.Saver(ROOM_W, "delta_notes")
        st.on_persist = sv.put
        st.apply({"kind": "rule", "op": "add", "text": RULE})
        n = st.apply({"kind": "note", "op": "add", "text": NOTE, "persist": True})
        await _settle(sv)
        room2 = _Room()
        st2 = deltanotes.Store()
        savers = worker_mod._restore_call_state(room2, BoardCache(), _hub(room2), st2)
        assert "delta_notes" in savers
        assert [e.text for e in st2.rule] == [RULE] and [e.id for e in st2.note] == [n["id"]]
        assert st2.note[0].persist is True
        st2.apply({"kind": "rule", "op": "rm", "id": st2.rule[0].id})          # weiter gespiegelt
        await _settle(savers["delta_notes"])
        assert callstate.load(ROOM_W, "delta_notes")["rule"] == []
        savers["delta_notes"].discard()                                         # Call-Ende
        assert callstate.load(ROOM_W, "delta_notes") is None
        _ = room

    asyncio.run(run())


# ---- Bridge (REST) -------------------------------------------------------------------- #
@pytest.fixture
def notes_worker(monkeypatch):
    w = WorkerSim()
    nh = deltanotes.Hub(w.room, is_operator=_is_op)

    async def rpc(caller: str, method: str, payload: str) -> str:
        assert method == deltanotes.RPC_METHOD
        return await nh.rpc(SimpleNamespace(caller_identity=caller, payload=payload))
    w.rpc = rpc

    def factory() -> FakeRoom:
        room = FakeRoom()

        async def perform_rpc(*, destination_identity: str, method: str, payload: str,
                              response_timeout: float = 10.0) -> str:
            me = next(s.identity for s in bridge.REGISTRY.sessions.values() if s.room is room)
            return await w.rpc(me, method, payload)
        room.local_participant.perform_rpc = perform_rpc
        return room
    monkeypatch.setattr(bridge, "ROOM_FACTORY", factory)
    return nh


def test_rest_delta_add_list_rm_and_errors(client, notes_worker):  # noqa: F811
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    r = client.post("/api/bridge/delta", headers=_h(a), json={"kind": "rule", "op": "add", "text": RULE})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert notes_worker.store.rule[0].text == RULE                            # Positivkontrolle: im Worker
    lst = client.post("/api/bridge/delta", headers=_h(a), json={"kind": "rule", "op": "list"}).json()
    assert [i["id"] for i in lst["items"]] == [rid] and lst["max"] == 20
    r = client.post("/api/bridge/delta", headers=_h(a), json={"kind": "note", "op": "add", "text": "x" * 301})
    assert r.status_code == 422 and "max 300" in r.json()["detail"]
    r = client.post("/api/bridge/delta", headers=_h(a), json={"kind": "rule", "op": "rm", "id": "r000000"})
    assert r.status_code == 404
    r = client.post("/api/bridge/delta", headers=_h(a), json={"kind": "rule", "op": "rm", "id": rid})
    assert r.status_code == 200 and r.json()["count"] == 0
    assert client.post("/api/bridge/delta", json={"kind": "rule", "op": "list"}).status_code == 401
