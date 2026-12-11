"""Delta 2: Buchhaltung je Agent (delta2/books.py, Karte XXXXXXXX/h6CSKAWu). Gleiche Regeln wie agent/ledger.py (#957),
hier die Verdrahtung: wer im Raum ist, was als Antwort zählt, wohin der Stand geht."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

from agent import ledger as lg
from agent.delta2.books import Books


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Pub:
    def __init__(self) -> None:
        self.sent: list = []

    async def __call__(self, topic, payload, to=None):  # noqa: ANN001, ANN204
        self.sent.append((topic, payload, to))
        return True


def _agent(ident: str) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, kind=0, attributes={"vh.role": "agent"})


def _rig(*agents: str, open_items=None):  # noqa: ANN001, ANN202
    clock, pub = _Clock(), _Pub()
    room = SimpleNamespace(remote_participants={a: _agent(a) for a in agents}
                           | {"gast-1": SimpleNamespace(identity="gast-1", kind=0, attributes={})})
    items = open_items if open_items is not None else {}
    hub = SimpleNamespace(board=SimpleNamespace(open_items=lambda op=None: items.get(op, [])))
    b = Books(room, publish=pub, is_agent=lambda p: p.attributes.get("vh.role") == "agent", hub=hub,
              qnet=lambda: None, clock=clock)
    return b, clock, pub, room, items


def test_erstes_paket_leer_nur_an_den_agenten_nie_an_menschen():
    async def run() -> None:
        b, _c, pub, _r, _i = _rig("claude-1")
        assert await b.tick() == 1
        ((topic, pkt, to),) = pub.sent
        assert topic == lg.TOPIC and to == ["claude-1"] and pkt["agent"] == "claude-1" and pkt["items"] == []
        assert await b.tick() == 0                      # gleicher Stand: nichts
    asyncio.run(run())


def test_altes_board_wird_gemeldet_und_status_schliesst_es():
    async def run() -> None:
        b, clock, pub, _r, _i = _rig("claude-1")
        await b.tick()
        clock.t += lg.thresholds()["board_stale_s"] + 1
        await b.tick()
        assert [i["kind"] for i in pub.sent[-1][1]["items"]] == ["board_stale"]
        b.on_board("claude-1", {"doing": "baut"})
        await b.tick()
        assert pub.sent[-1][1]["items"] == []            # leer werden: sofort
    asyncio.run(run())


def test_weitergabe_ohne_antwort_und_say_beantwortet():
    async def run() -> None:
        b, clock, pub, _r, _i = _rig("claude-1")
        b.on_board("claude-1", {"doing": "x"})
        await b.tick()
        b.on_routed("claude-1", {"id": "d2r-1", "text": "nie im Paket"})
        clock.t += lg.thresholds()["unanswered_turn_s"] + 1
        b.on_board("claude-1", {"doing": "x"})            # Board frisch, damit nur die Weitergabe offen ist
        clock.t += lg.LEDGER_MIN_GAP_S
        await b.tick()
        items = pub.sent[-1][1]["items"]
        assert [(i["kind"], i["ref"]) for i in items] == [("unanswered_turn", "d2r-1")]
        assert "nie im Paket" not in str(items)           # nie Inhalte, nur ids
        b.on_answered("claude-1")
        assert b.wake.is_set()                            # sofort neu rechnen (F5)
        await b.tick()
        assert pub.sent[-1][1]["items"] == []
    asyncio.run(run())


def test_wartet_ohne_karte_und_neue_entscheidung_schliesst():
    async def run() -> None:
        b, clock, pub, _r, items = _rig("claude-1")
        b.on_board("claude-1", {"doing": "x", "wait_state": "waiting"})
        clock.t += lg.thresholds()["waiting_without_card_s"] + 1
        b.on_board("claude-1", {"doing": "x", "wait_state": "waiting"})
        await b.tick()
        assert [i["kind"] for i in pub.sent[-1][1]["items"]] == ["waiting_without_card"]
        items["claude-1"] = [object()]                    # Agent hat eine Entscheidung gestellt
        await b.tick()
        assert pub.sent[-1][1]["items"] == []
    asyncio.run(run())


def test_agent_geht_buch_wird_geraeumt():
    async def run() -> None:
        b, _c, _p, room, _i = _rig("claude-1")
        await b.tick()
        del room.remote_participants["claude-1"]
        await b.tick()
        assert "claude-1" not in b.led.books and "claude-1" not in b.open_seen
    asyncio.run(run())


def test_worker_verdrahtung():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "Books(room, publish=publish, is_agent=is_agent, hub=dec_hub, qnet=lambda: board.qnet)" in src
    assert "books.start()" in src and "books.stop()" in src
    assert "books.on_board(sender, data)" in src and "books.on_answered(sender)" in src
    assert "books.on_routed(hit.identity, payload)" in src


def test_zahlen_gehen_nur_an_den_besitzer_gast_bekommt_nichts():
    """Vertrag Team 19.11.: vh.ledger_counts nur an Menschen mit vh.owner=1, ohne Inhalt."""
    async def run() -> None:
        b, clock, pub, room, _i = _rig("claude-1")
        room.remote_participants["host-oli"] = SimpleNamespace(identity="host-oli", kind=0, attributes={"vh.owner": "1"})
        await b.tick()
        b.on_routed("claude-1", {"id": "d2r-geheim", "text": "Inhalt"})
        clock.t += lg.thresholds()["unanswered_turn_s"] + lg.LEDGER_MIN_GAP_S
        await b.tick()
        counts = [(p, to) for t, p, to in pub.sent if t == lg.COUNTS_TOPIC]
        assert counts and all(to == ["host-oli"] for _p, to in counts)
        assert all("gast-1" not in to for t, _p, to in pub.sent)
        assert "geheim" not in str(counts) and "Inhalt" not in str(counts)
    asyncio.run(run())


def test_besitzer_laedt_neu_bekommt_genau_ein_paket():
    """Review #1000 B1: nach Reload (gleiche identity) war die Anzeige leer, bis sich n änderte."""
    async def run() -> None:
        b, clock, pub, room, _i = _rig("claude-1")
        oli = SimpleNamespace(identity="host-oli", kind=0, attributes={"vh.owner": "1"})
        room.remote_participants["host-oli"] = oli
        await b.tick()
        clock.t += lg.thresholds()["board_stale_s"] + 1
        await b.tick()
        n = lambda: sum(1 for t, _p, _to in pub.sent if t == lg.COUNTS_TOPIC)  # noqa: E731
        assert n() == 1
        await b.tick()
        assert n() == 1                                   # gleicher Stand: nichts
        b.on_connected(oli)                               # Reload
        assert b.wake.is_set()
        await b.tick()
        await b.tick()
        assert n() == 2                                   # genau ein neues Paket
        b.on_connected(SimpleNamespace(identity="gast-1", kind=0, attributes={}))   # Gast: nichts
        await b.tick()
        assert n() == 2
    asyncio.run(run())
