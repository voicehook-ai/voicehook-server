"""Call-Zustand überlebt einen Deploy (Vorfall 19.10.2026 prime-solar-lumen-WG7Q: nach dem
Deploy waren alle offenen Entscheidungen weg, Nummerierung neu ab #2).

Neustart des Workers = neuer decisions.Hub / BoardCache im selben Raum mit demselben
State-Verzeichnis (callstate.py); Neustart von voicehook-http = neuer TestClient mit leerer
Registry (wie test_bridge_persist). Positivkontrolle: auf origin/main rot (callstate fehlt)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agent import bridge, bridge_store, callstate
from agent import worker as worker_mod
from agent.boardcache import BoardCache
from agent.decisions import Hub
from agent.server import app

from .test_bridge import FakeRoom, _env, _h, _join, _wait, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import _vote, worker  # noqa: F401  (Fixture)
from .test_relay_decide_status import _mint, _multi_agent_opt_out  # noqa: F401  (autouse)

ROOM_W = "prime-solar-lumen-WG7Q"
OP = "claude-bridge-1"
HUMAN = "host-user"


class _Room:
    """Worker-Sicht: Raum mit einem Menschen und einem Agenten, merkt sich alle Pakete."""

    def __init__(self, ops: tuple[str, ...] = (OP,)) -> None:
        self.name = ROOM_W
        self.sent: list[tuple[str, dict, list[str]]] = []
        self.remote_participants = {HUMAN: SimpleNamespace(identity=HUMAN, name="Inhaber", attributes={}, kind=0)}
        for op in ops:
            self.add_op(op)
        self.local_participant = SimpleNamespace(identity="voice-ai-1", publish_data=self._pub)

    def add_op(self, op: str) -> None:
        self.remote_participants[op] = SimpleNamespace(identity=op, name=op, kind=0,
                                                       attributes={"vh.role": "agent", "vh.name": "Claude"})

    async def _pub(self, payload: bytes, topic: str = "", reliable: bool = True,
                   destination_identities: list[str] | None = None) -> None:
        self.sent.append((topic, json.loads(payload), list(destination_identities or [])))


def _is_op(p) -> bool:  # noqa: ANN001
    return (getattr(p, "attributes", None) or {}).get("vh.role") == "agent"


def _hub(room: _Room) -> Hub:
    return Hub(room, is_human=lambda p: not _is_op(p), is_operator=_is_op,
               human_label=lambda p: p.name, agent_label=lambda p: p.attributes.get("vh.name", ""))


async def _rpc(hub: Hub, caller: str, **req) -> dict:
    return json.loads(await hub.rpc(SimpleNamespace(caller_identity=caller, payload=json.dumps(req))))


async def _click(hub: Hub, did: str, verdict: str, option=None) -> None:  # noqa: ANN001
    pkt = SimpleNamespace(participant=hub.room.remote_participants[HUMAN],
                          data=json.dumps({"id": did, "verdict": verdict, "option": option}).encode())
    await hub.on_vote(pkt)


async def _settle(*savers: callstate.Saver) -> None:
    await asyncio.sleep(0)
    for sv in savers:
        await sv.drain()
    await asyncio.sleep(0)


# ---- callstate ---------------------------------------------------------------------- #
def test_store_roundtrip_same_file_as_bridge_private_prune_delete():
    assert callstate.save("r1", "decisions", {"counter": 3})
    callstate.save("r1", "boards", {"x": 1})
    callstate.save("r2", "decisions", {"counter": 1})
    assert callstate.load("r1", "decisions") == {"counter": 3}
    assert bridge_store.db_path().stat().st_mode & 0o077 == 0     # dieselbe 0600-Datei
    assert callstate.parts("r1") == ["boards", "decisions"]
    callstate.delete("r1")
    assert callstate.load("r1", "decisions") is None and callstate.load("r2", "decisions") == {"counter": 1}
    callstate.save("r3", "decisions", {"a": 1}, now=1.0)            # verwaist
    assert callstate.load("r3", "decisions") is None


def test_store_off_with_bridge_persist_switch(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_PERSIST", "0")
    assert callstate.save("r1", "decisions", {"a": 1}) is False
    assert callstate.load("r1", "decisions") is None


# ---- Worker-Neustart: Decision Board -------------------------------------------------- #
def test_decisions_survive_worker_restart_counter_continues_and_page_gets_them():
    async def run() -> None:
        room = _Room()
        hub = _hub(room)
        sv = callstate.Saver(ROOM_W, "decisions")
        hub.on_persist = sv.put
        one = await _rpc(hub, OP, question="Deploy?")
        two = await _rpc(hub, OP, question="Farbe?", options=["rot", "blau"], recommend=1)
        helper = await _rpc(hub, OP, question="Helfer fragt?", sender="Mac: Produkt To-dos")
        await _click(hub, one["id"], "yes")
        await _settle(sv)
        assert [one["number"], two["number"], helper["number"]] == [1, 2, 3]

        # alte Farbe hart gestoppt, Redispatch: neuer Worker, neuer Hub im selben Raum
        room2 = _Room()
        hub2 = _hub(room2)
        savers = worker_mod._restore_call_state(room2, BoardCache(), hub2)
        assert set(hub2.board.items) == {one["id"], two["id"], helper["id"]}
        done = hub2.board.items[one["id"]]
        assert (done.state, done.verdict, done.by) == ("decided", "yes", "Inhaber")
        assert hub2.board.items[two["id"]].options == ["rot", "blau"]
        assert hub2.board.items[helper["id"]].sender == "Mac: Produkt To-dos"
        await asyncio.sleep(0.05)
        # Seite bekommt den ganzen Stand ohne eigenes Zutun: reset + alle Items
        st = [o for t, o, d in room2.sent if t == "delta.decisions" and d == [HUMAN]]
        assert st[0] == {"op": "reset"} and [o["item"]["n"] for o in st[1:]] == [1, 2, 3]
        # Nummerierung läuft weiter, nie wieder #1/#2
        nxt = await _rpc(hub2, OP, question="Noch eine?")
        assert nxt["number"] == 4
        # Antwort nach dem Neustart erreicht den Anleger
        await _click(hub2, two["id"], "option", 0)
        ev = [o for t, o, d in room2.sent if t == "operator.decision" and d == [OP]]
        assert ev and ev[-1]["id"] == two["id"] and ev[-1]["option"] == 0
        await _settle(*savers.values())
        assert callstate.load(ROOM_W, "decisions")["counter"] == 4
        # Call-Ende: Stand weg, späte Schreiber schreiben nicht mehr
        worker_mod._mark_room_ended(ROOM_W, "host_left")
        for s in savers.values():
            s.close()
        savers["decisions"].put({"counter": 99})
        await _settle(*savers.values())
        assert callstate.parts(ROOM_W) == []

    asyncio.run(run())


def test_answer_while_owner_away_is_sent_when_he_is_back():
    """voicehook-http startet neu, die Bridge ist kurz nicht im Raum: der Klick des Menschen
    darf nicht verloren gehen (LiveKit verwirft Pakete an Abwesende still)."""
    async def run() -> None:
        room = _Room()
        hub = _hub(room)
        one = await _rpc(hub, OP, question="Deploy?")
        del room.remote_participants[OP]                    # Bridge verbindet gerade neu
        await _click(hub, one["id"], "no")
        assert hub.board.items[one["id"]].notified is False
        room.add_op(OP)
        assert hub.on_operator_connected(OP) == 1
        await asyncio.sleep(0.05)
        ev = [o for t, o, d in room.sent if t == "operator.decision" and d == [OP]]
        assert len(ev) == 2 and ev[-1]["verdict"] == "no"   # einmal ins Leere, einmal nachgeschickt
        assert hub.board.items[one["id"]].notified is True
        assert hub.on_operator_connected(OP) == 0           # nie doppelt

    asyncio.run(run())


def test_change_window_follows_wall_clock_across_restart():
    async def run() -> None:
        room = _Room()
        hub = _hub(room)
        one = await _rpc(hub, OP, question="Deploy?")
        await _click(hub, one["id"], "yes")
        snap = hub.board.to_dict()
        hub2 = _hub(_Room())
        hub2.restore(snap)
        it = hub2.board.items[one["id"]]
        assert not it.locked and hub2.board.can_change(it, HUMAN)   # kurzer Neustart: noch änderbar
        snap["items"][0]["decided_at"] -= 60
        hub3 = _hub(_Room())
        hub3.restore(snap)
        assert hub3.board.expire_locks() and hub3.board.items[one["id"]].locked

    asyncio.run(run())


# ---- Worker-Neustart / HTTP-Neustart: Board-Cache ------------------------------------- #
def _status(c: BoardCache, op: str, obj: dict, topic: str = "operator.status") -> None:
    c.note(topic, op, json.dumps(obj).encode())


def test_boards_helper_boards_feed_and_cards_survive_worker_restart():
    async def run() -> None:
        room = _Room(ops=(OP, "deepseek-b"))
        c = BoardCache()
        hub = _hub(room)
        savers = worker_mod._restore_call_state(room, c, hub)
        _status(c, OP, {"doing": "Haupt", "open": ["a"]})
        _status(c, OP, {"sub": "Mac: Produkt To-dos", "doing": "Helfer", "open": ["h"]})
        _status(c, OP, {"lines": ["12:00:01 Bash: test"]}, "operator.activity")
        _status(c, OP, {"id": "c1", "kind": "text", "title": "Karte"}, "operator.card")
        _status(c, "deepseek-b", {"doing": "weg"})
        c.forget("deepseek-b")                               # vor dem Neustart gegangen
        await _settle(*savers.values())

        room2 = _Room(ops=(OP,))
        c2 = BoardCache()
        worker_mod._restore_call_state(room2, c2, _hub(room2))
        assert sorted((t, json.loads(p).get("doing")) for t, p in c2.replay()) == sorted(
            [(t, json.loads(p).get("doing")) for t, p in c.replay()])
        await asyncio.sleep(0.05)
        got = [(t, o.get("doing"), o.get("sub")) for t, o, d in room2.sent if d == [HUMAN] and t.startswith("operator.")]
        assert ("operator.status", "Haupt", None) in got and ("operator.status", "Helfer", "Mac: Produkt To-dos") in got
        assert any(t == "operator.activity" for t, _, _ in got) and any(t == "operator.card" for t, _, _ in got)
        assert all(o.get("op") != "deepseek-b" for _, o, _ in room2.sent)   # Gegangene nie ausspielen
        assert c2.back("deepseek-b") == 1                    # kommt er zurück, gilt sein Stand wieder

    asyncio.run(run())


def test_operator_reconnect_keeps_board_for_reload():
    """HTTP-Neustart: die Bridge trennt und verbindet unter derselben Identität neu. Ein
    Browser, der danach neu lädt, sieht Haupt- und Helfer-Board weiterhin."""
    c = BoardCache()
    _status(c, OP, {"doing": "Haupt"})
    _status(c, OP, {"sub": "Mac: A", "doing": "Helfer"})
    c.forget(OP)
    assert c.replay() == []
    assert c.back(OP) == 2
    assert sorted(json.loads(p)["doing"] for _, p in c.replay()) == ["Haupt", "Helfer"]
    # neueres Paket nach der Rückkehr wird nie vom alten Stand überschrieben
    c.forget(OP)
    _status(c, OP, {"doing": "neu"})
    c.back(OP)
    assert sorted(json.loads(p)["doing"] for _, p in c.replay()) == ["Helfer", "neu"]


# ---- HTTP-Neustart: Helfer-Inbox und wartende helper_decision ------------------------- #
def test_helper_inbox_and_pending_helper_decision_survive_http_restart(monkeypatch, worker):  # noqa: F811
    with TestClient(app) as c:
        j = _join(c, name="dev2", identity="dev2-bridge")
        tok = _mint(c, j)
        one = c.post("/api/activity/relay/decide", headers=_h(tok),
                     json={"from": "Produkt To-dos", "question": "Deploy now?", "options": ["jetzt", "morgen"]}).json()
        s = bridge.REGISTRY.get(j["session"])
        _vote(worker, s, one["id"], "option", 1)
        _wait(lambda: s.relay_inbox.get("Mac: Produkt To-dos"))
        _wait(lambda: (callstate.load(s.room_name, s.relay_part()) or {}).get("pending"))
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "DRAINING", False)
    with TestClient(app) as c2:
        n = c2.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
        assert {k: n.get(k) for k in ("type", "from", "label", "id", "question", "option")} == {
            "type": "helper_decision", "from": "Produkt To-dos", "label": "Mac", "id": one["id"],
            "question": "Deploy now?", "option": 1}
        got = c2.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Produkt To-dos", "timeout": 0}).json()
        assert [(e["type"], e["id"], e["option"]) for e in got["events"]] == [("decision", one["id"], 1)]
        s2 = bridge.REGISTRY.get(j["session"])
        _wait(lambda: callstate.load(s2.room_name, s2.relay_part()) == {
            **callstate.load(s2.room_name, s2.relay_part()), "inbox": {}, "pending": []})
        # Session-Ende: ihr Zustand ist weg
        c2.post("/api/bridge/leave", headers=_h(j["session"]), json={})
        assert callstate.load(s2.room_name, s2.relay_part()) is None


def test_rotated_relay_token_stays_revoked_after_http_restart(monkeypatch):
    with TestClient(app) as c:
        j = _join(c, name="dev2", identity="dev2-bridge")
        old = c.post("/api/helper/credential", headers=_h(j["session"]), json={"label": "Mac"}).json()["token"]
        new = c.post("/api/helper/credential", headers=_h(j["session"]),
                     json={"label": "Mac", "rotate": True}).json()["token"]
        s = bridge.REGISTRY.get(j["session"])
        _wait(lambda: (callstate.load(s.room_name, s.relay_part()) or {}).get("revoked"))
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "DRAINING", False)
    with TestClient(app) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(j["session"])).status_code == 200
        assert c2.post("/api/activity/relay", headers=_h(old), json={"text": "x"}).status_code == 403
        assert c2.post("/api/activity/relay", headers=_h(new), json={"text": "x"}).status_code == 200


def test_cli_hub_inbox_survives_http_restart(monkeypatch):
    """Haupt-Agent per WebRTC (CLI): sein Hub wird nach dem Neustart aus dem Pump-Token neu
    gebaut und holt die Helfer-Inbox und Fragen-Notizen zurück; Hub-Ende löscht sie."""
    from agent import helper_hub

    monkeypatch.setattr(helper_hub, "_room_ended", lambda room: None)

    async def run() -> None:
        hubs = helper_hub.Hubs()
        h = hubs.open(ROOM_W, "claude-cli-ab12")
        h.relay_note("d0000aaaa", "Mac", "Produkt To-dos", "Deploy?")
        h.relay_inbox_put("Mac: Produkt To-dos", {"type": "decision", "id": "d0000aaaa", "verdict": "yes"})
        await asyncio.sleep(0.05)
        await h._relay_saver.drain()
        pump = h.pump_token(600)
        h2 = helper_hub.Hubs().by_pump(pump)                 # neuer Prozess, leerer Speicher
        assert h2 is not None and h2 is not h
        assert h2.helper_decision_event("Mac: Produkt To-dos", {"id": "d0000aaaa"})["question"] == "Deploy?"
        assert [e["id"] for e in await h2.relay_take("Mac: Produkt To-dos", 0)] == ["d0000aaaa"]
        h2.end_now("main_gone")
        assert callstate.load(ROOM_W, h2.relay_part()) is None

    asyncio.run(run())
