"""Board-Auto-Hygiene (Produktentscheidung 26.10.2026): das Board im Call war voll mit Altem.

1. Beantwortete Karte verschwindet nach Zustellung der Antwort vom Board (bleibt im Verlauf); der
   Eigentümer darf sie ausblenden (delete -> ok statt 409).
2. Session-Ende räumt Board und Karten des Agenten bzw. Helfers ab; Unbeantwortetes bleibt als
   "offen geblieben" im Verlauf.
3. ttl_s je Karte bzw. Board-Eintrag (optional, kein Default): abgelaufen = ausgeblendet.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from agent import decisions as dm
from agent.boardcache import BoardCache
from agent.decisions import DecisionError
from agent.entrymeta import MetaError, check_board_meta, clean_meta, wire_board_meta

from .test_decisions import _PEERS, _board, _hub, _rpc, _vote


def _ids(hub) -> list[str]:
    return [i.id for i in hub.board.visible()]


def _states(lp) -> list[dict]:
    return [o for o, _d in lp.sent.topics(dm.TOPIC_STATE)]


async def _answer(hub, did: str) -> None:
    await hub.on_vote(_vote("inhaber", {"id": did, "verdict": "yes"}))
    await asyncio.sleep(0)


# ----- 1. Auto-close bei Antwort ----------------------------------------------------

def test_answered_card_leaves_board_after_delivery_but_stays_in_history():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        # Repro des Fehlers: beantwortet, zugestellt, fest, aber vorher blieb sie ewig sichtbar
        await _answer(hub, a["id"])
        it = hub.board.items[a["id"]]
        assert it.state == "decided" and it.notified          # Antwort an den Anleger raus
        assert a["id"] in _ids(hub)                            # Änderungsfenster: noch sichtbar
        hub.on_operator_packet("operator.say", "dev2-bridge")  # Anleger hat danach gesprochen: fest
        lp.sent.clear()
        hub.tick()
        await asyncio.sleep(0)
        assert a["id"] not in _ids(hub)                        # jetzt weg vom Board
        assert _states(lp)[-1] == {"op": "delete", "id": a["id"]}
        assert (it.hidden, it.closed) == (True, dm.ANSWERED)
        # Verlauf: Karte und Antwort bleiben (items, callstate, RPC recent)
        assert a["id"] in hub.board.items and it.verdict == "yes"
        assert [r["id"] for r in hub.board.recent_listing("x")] == [a["id"]]
        row = hub.board.recent_listing("x")[0]
        assert row["hidden"] and row["closed"] == "answered" and row["verdict"] == "yes"
        d = hub.board.to_dict()
        assert any(i["id"] == a["id"] and i["hidden"] for i in d["items"])
        # Neuer Browser bekommt sie nicht mehr im Replay
        lp.sent.clear()
        await hub.replay_to("inhaber")
        assert a["id"] not in json.dumps(_states(lp))
    asyncio.run(go())


def test_open_unanswered_card_stays_visible_positive_control():
    async def go():
        hub, _lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Offen?"})
        base = hub.board.wall()
        for i in range(1, 4):
            hub.board.wall = lambda n=i: base + 10_000 * n   # viel Zeit vergeht, kein ttl_s
            hub.tick()
        assert _ids(hub) == [a["id"]] and hub.board.items[a["id"]].state == "open"
    asyncio.run(go())


def test_helper_card_hidden_only_after_delivery_ack():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Helfer?", "sender": "devbox: H1"})
        await _answer(hub, a["id"])
        hub.on_operator_packet("operator.say", "dev2-bridge")
        hub.tick()
        await asyncio.sleep(0)
        assert a["id"] in _ids(hub)                    # noch nicht beim Helfer angekommen
        hub.on_ack("devbox: H1", [a["id"]])
        await asyncio.sleep(0)
        assert a["id"] not in _ids(hub)
        assert _states(lp)[-1] == {"op": "delete", "id": a["id"]}
        assert hub.board.items[a["id"]].delivered
    asyncio.run(go())


def test_delete_answered_card_is_ok_for_owner_not_409():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Q?"})
        await _answer(hub, a["id"])
        lp.sent.clear()
        r = await _rpc(hub, "dev2-bridge", {"id": a["id"], "delete": True})
        assert r["ok"] and r["deleted"] and r["hidden"]                 # vorher: 409 already decided
        assert _states(lp)[-1] == {"op": "delete", "id": a["id"]}
        assert a["id"] in hub.board.items and a["id"] not in _ids(hub)  # Verlauf bleibt
        assert hub.board.items[a["id"]].closed == dm.OWNER
        again = await _rpc(hub, "dev2-bridge", {"id": a["id"], "delete": True})
        assert again["ok"]                                              # idempotent
        # fremder Agent darf weiterhin nicht (403), Ändern einer beantworteten Karte bleibt 409
        b = await _rpc(hub, "dev2-bridge", {"question": "Q2?"})
        await _answer(hub, b["id"])
        assert (await _rpc(hub, "claude-x", {"id": b["id"], "delete": True}))["status"] == 403
        assert (await _rpc(hub, "dev2-bridge", {"id": b["id"], "question": "Neu?"}))["status"] == 409
    asyncio.run(go())


def test_delete_open_card_still_removes_it():
    b, _ = _board()
    a = b.apply("op-a", "dev2", {"question": "Q?"})[1]
    _it, res, dropped = b.apply("op-a", "dev2", {"id": a["id"], "delete": True})
    assert res["deleted"] and "hidden" not in res and dropped == [a["id"]] and a["id"] not in b.items


# ----- 2. Auto-close bei Session-Ende -----------------------------------------------

def test_session_end_clears_cards_open_ones_stay_in_history_as_left_open():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        keep = await _rpc(hub, "claude-x", {"question": "Fremde Frage?"})
        done = await _rpc(hub, "dev2-bridge", {"question": "Beantwortet?"})
        await _answer(hub, done["id"])
        openq = await _rpc(hub, "dev2-bridge", {"question": "Unbeantwortet?"})
        lp.sent.clear()
        n = hub.on_operator_left("dev2-bridge", terminal=True)
        await asyncio.sleep(0)
        assert n == 2
        assert _ids(hub) == [keep["id"]]                          # nur die fremde Karte bleibt
        dels = {o["id"] for o in _states(lp) if o["op"] == "delete"}
        assert dels == {done["id"], openq["id"]}
        o = hub.board.items[openq["id"]]
        assert (o.state, o.verdict, o.closed, o.hidden) == ("decided", dm.VOID, dm.LEFT_OPEN, True)
        row = next(r for r in hub.board.recent_listing("x") if r["id"] == openq["id"])
        assert row["unresolved"] and row["hidden"]                # "offen geblieben" im Verlauf
        assert not lp.sent.topics(dm.TOPIC_EVENT)                 # kein Ereignis an den Gegangenen
        assert hub.board.items[done["id"]].closed == dm.ANSWERED
    asyncio.run(go())


def test_transient_disconnect_hides_answered_but_keeps_open_for_comeback():
    async def go():
        hub, _lp = _hub(*_PEERS.values())
        done = await _rpc(hub, "dev2-bridge", {"question": "Beantwortet?"})
        await _answer(hub, done["id"])
        openq = await _rpc(hub, "dev2-bridge", {"question": "Noch offen?"})
        hub.on_operator_left("dev2-bridge", terminal=False)
        assert _ids(hub) == [openq["id"]] and hub.board.items[openq["id"]].state == "open"
    asyncio.run(go())


def test_helper_session_end_only_clears_that_helper():
    async def go():
        hub, _lp = _hub(*_PEERS.values())
        h1 = await _rpc(hub, "dev2-bridge", {"question": "Von H1?", "sender": "devbox: H1"})
        h2 = await _rpc(hub, "dev2-bridge", {"question": "Von H2?", "sender": "devbox: H2"})
        main = await _rpc(hub, "dev2-bridge", {"question": "Vom Agenten?"})
        hub.on_operator_left("dev2-bridge", "other-box: H1", terminal=True)   # Rechnername egal (helper_ident)
        assert set(_ids(hub)) == {h2["id"], main["id"]}
        assert hub.board.items[h1["id"]].closed == dm.LEFT_OPEN
    asyncio.run(go())


def test_orphan_close_after_grace_hides_too():
    b, _ = _board()
    a = b.apply("gone", "dev2", {"question": "Q?"})[1]
    b.close_orphans(lambda op: False, lambda label: False, ttl=0)
    b.close_orphans(lambda op: False, lambda label: False, ttl=0)
    it = b.items[a["id"]]
    assert it.hidden and it.closed == dm.LEFT_OPEN and a["id"] not in [i.id for i in b.visible()]


# ----- 3. ttl_s ---------------------------------------------------------------------

def test_ttl_s_hides_open_card_and_tells_owner_without_ttl_it_stays():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        clock = {"t": 1_760_000_000.0}
        hub.board.wall = lambda: clock["t"]
        a = await _rpc(hub, "dev2-bridge", {"question": "Mit ttl?", "ttl_s": 60})
        b = await _rpc(hub, "dev2-bridge", {"question": "Ohne ttl?"})
        clock["t"] += 59
        hub.tick()
        assert set(_ids(hub)) == {a["id"], b["id"]}
        lp.sent.clear()
        clock["t"] += 2
        hub.tick()
        await asyncio.sleep(0)
        assert _ids(hub) == [b["id"]]                                  # nur die mit ttl_s ist weg
        it = hub.board.items[a["id"]]
        assert (it.state, it.hidden, it.closed) == ("expired", True, dm.TTL)
        assert {"op": "delete", "id": a["id"]} in _states(lp)
        ev = [o for o, d in lp.sent.topics(dm.TOPIC_EVENT) if d == ["dev2-bridge"]]
        assert ev and ev[-1]["verdict"] == "expired" and "auto" not in ev[-1]
        # Ohne ttl_s bleibt sie beliebig lang
        clock["t"] += 10**7
        hub.tick()
        assert _ids(hub) == [b["id"]] and hub.board.items[b["id"]].state == "open"
        # History: abgelaufene Karte steht in recent
        assert a["id"] in [r["id"] for r in hub.board.recent_listing("x")]
    asyncio.run(go())


def test_ttl_s_on_update_restarts_clock_and_listing_shows_expiry():
    b, _ = _board()
    t = {"v": 1_760_000_000.0}
    b.wall = lambda: t["v"]
    a = b.apply("op-a", "dev2", {"question": "Q?", "ttl_s": 100})[1]
    t["v"] += 90
    b.apply("op-a", "dev2", {"id": a["id"], "ttl_s": 100})
    t["v"] += 50
    assert b.expire_ttl() == []
    assert b.open_listing("op-a")[0]["expires_in_s"] == 50
    t["v"] += 51
    assert [i.id for i in b.expire_ttl()] == [a["id"]]


@pytest.mark.parametrize("bad", [0, -5, True, "60", float("inf"), float("nan")])
def test_ttl_s_invalid_is_422(bad):
    with pytest.raises(DecisionError) as e:
        dm.check_request({"question": "Q?", "ttl_s": bad})
    assert e.value.status == 422


def test_ttl_s_on_done_card_and_answered_card():
    b, _ = _board()
    t = {"v": 1_760_000_000.0}
    b.wall = lambda: t["v"]
    d = b.apply("op-a", "dev2", {"card_type": "done", "title": "Produkt: der Google Login ist behoben.", "summary": "ok", "ttl_s": 30})[1]
    t["v"] += 31
    gone = b.expire_ttl()
    assert [i.id for i in gone] == [d["id"]] and b.items[d["id"]].state == "expired"
    q = b.apply("op-a", "dev2", {"question": "Q?", "ttl_s": 10})[1]
    b.decide(q["id"], "yes", None, "h", "H", "click")
    t["v"] += 11
    [it] = b.expire_ttl()
    assert it.state == "decided" and it.verdict == "yes" and it.hidden       # Antwort bleibt im Verlauf


def test_state_survives_restart_incl_hidden_and_ttl():
    b, _ = _board()
    a = b.apply("op-a", "dev2", {"question": "Q?", "ttl_s": 5})[1]
    b.items[a["id"]].hidden, b.items[a["id"]].closed = True, dm.OWNER
    b2, _ = _board()
    assert b2.load_dict(json.loads(json.dumps(b.to_dict()))) == 1
    it = b2.items[a["id"]]
    assert (it.hidden, it.closed, it.ttl_s) == (True, "owner", 5.0) and b2.visible() == []


# ----- ttl_s je Board-Eintrag (BoardCache, entrymeta) -------------------------------

def _pkt(**kw) -> bytes:
    return json.dumps(kw).encode()


class _Clk:
    t = 100.0

    def __call__(self) -> float:
        return self.t


def test_board_entry_ttl_expires_and_stays_hidden_on_resend():
    clk = _Clk()
    c = BoardCache(clock=clk)
    board = {"doing": "baut", "open": ["alt", "neu"], "done": ["x"],
             "meta": {"open": [{"ttl_s": 30}, {}], "done": [{"ttl_s": 5}]}}
    assert c.note("operator.status", "a", _pkt(**board)) is None            # frisch: nichts abgelaufen
    clk.t += 6
    [(snd, topic, fix)] = c.sweep()
    assert (snd, topic) == ("a", "operator.status") and fix["done"] == [] and fix["open"] == ["alt", "neu"]
    clk.t += 25
    [(_s, _t, fix)] = c.sweep()
    assert fix["open"] == ["neu"] and fix["meta"]["open"] == [{}] and fix["doing"] == "baut"
    assert c.sweep() == []                                                  # nichts Neues
    # die CLI wiederholt das Board unverändert: abgelaufene bleiben draußen, Korrektur geht raus
    clk.t += 600
    fix = c.note("operator.status", "a", _pkt(**board))[2]
    assert fix["open"] == ["neu"] and fix["done"] == []
    [(pl, _)] = [(json.loads(p), t) for t, p in c.replay()]
    assert pl["open"] == ["neu"] and pl["done"] == [] and pl["replay"]
    # Eintrag ohne ttl_s bleibt beliebig lang
    clk.t += 10**7
    assert c.sweep() == []
    assert json.loads(c.replay()[0][1])["open"] == ["neu"]


def test_board_entry_ttl_doing_and_helper_board_empties_out():
    clk = _Clk()
    c = BoardCache(clock=clk)
    c.note("operator.status", "a", _pkt(sub="devbox: H", doing="arbeitet", meta={"doing": {"ttl_s": 10}}))
    assert len(c.replay()) == 1
    clk.t += 11
    [(_s, _t, fix)] = c.sweep()
    assert fix["sub"] == "devbox: H" and fix["doing"] == ""
    assert c.replay() == []                                                 # leeres Helfer-Board fällt raus


def test_board_end_clears_helper_or_everything_of_agent():
    c = BoardCache()
    c.note("operator.status", "a", _pkt(doing="haupt"))
    c.note("operator.status", "a", _pkt(sub="devbox: H1", doing="eins"))
    c.note("operator.status", "a", _pkt(sub="devbox: H2", doing="zwei"))
    c.note("operator.status", "b", _pkt(doing="fremd"))
    c.note("operator.activity", "a", _pkt(lines=["12:00:00 x"]))
    out = c.end("a", "box: H1")
    assert out == [("a", "operator.status", {"doing": "", "open": [], "done": [], "sub": "devbox: H1"})]
    left = {(json.loads(p).get("op"), json.loads(p).get("sub")) for _t, p in c.replay()}
    assert ("a", "devbox: H2") in left and ("a", "devbox: H1") not in left
    out = c.end("a")
    assert len(out) == 2 and {o[2].get("sub") for o in out} == {None, "devbox: H2"}
    remaining = {(json.loads(p)["op"], t) for t, p in c.replay()}
    assert remaining == {("a", "operator.activity"), ("b", "operator.status")}   # Feed + fremder Agent bleiben


def test_entrymeta_accepts_ttl_s_on_board_entries_only():
    board = {"open": ["x"], "done": []}
    assert check_board_meta({"doing": {"ttl_s": 5}, "open": [{"ttl_s": 7.5}]}, board) == {
        "doing": {"ttl_s": 5.0}, "open": [{"ttl_s": 7.5}]}
    for bad in (0, -1, True, "9"):
        with pytest.raises(MetaError):
            check_board_meta({"open": [{"ttl_s": bad}]}, board)
    from agent.entrymeta import check_meta
    with pytest.raises(MetaError):
        check_meta({"ttl_s": 5}, "activity")                                 # Feed-Zeilen kennen ttl_s nicht
    assert clean_meta({"ttl_s": 9}, ttl=True) == {"ttl_s": 9.0} and clean_meta({"ttl_s": 9}) == {}


def test_ttl_survives_server_published_helper_board_wire_format():
    from agent.board import normalize_board

    b = normalize_board({"doing": "d", "open": ["a", "b"], "done": [],
                         "meta": {"open": [{}, {"ttl_s": 20}], "doing": {"ttl_s": 3}}})
    wire = wire_board_meta(b)
    assert wire == {"doing": {"ttl_s": 3.0}, "open": [{}, {"ttl_s": 20.0}]}
