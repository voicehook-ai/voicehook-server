"""BoardCache: letzter Stand von operator.status/operator.activity je Operator wird einem
neuen Browser erneut geschickt, nur an ihn (Produktentscheidung 08.10.2026)."""

from __future__ import annotations

import asyncio
import json

from agent.boardcache import BoardCache


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class _LP:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def publish_data(self, payload, topic, reliable, destination_identities):  # noqa: ANN001
        self.sent.append({"topic": topic, "to": destination_identities, "obj": json.loads(payload)})


class _Room:
    def __init__(self) -> None:
        self.local_participant = _LP()


def test_replay_letzter_stand_je_operator_und_topic_mit_alter():
    clk = _Clock()
    c = BoardCache(clock=clk)
    c.note("operator.status", "claude-a", json.dumps({"doing": "alt"}).encode())
    clk.t = 110.0
    c.note("operator.status", "claude-a", json.dumps({"doing": "neu", "open": ["x"]}).encode())
    c.note("operator.activity", "deepseek-b", json.dumps({"lines": ["12:00:01 Bash: test"]}).encode())
    clk.t = 125.0
    out = [(t, json.loads(p)) for t, p in c.replay()]
    assert [t for t, _ in out] == ["operator.status", "operator.activity"]
    st = out[0][1]
    assert st == {"doing": "neu", "open": ["x"], "op": "claude-a", "age_s": 15.0, "replay": True}
    assert out[1][1]["op"] == "deepseek-b" and out[1][1]["lines"] == ["12:00:01 Bash: test"]


def test_ignoriert_fremde_topics_kaputtes_json_und_ohne_absender():
    c = BoardCache()
    c.note("operator.say", "claude-a", b'{"text": "hi"}')
    c.note("operator.status", "claude-a", b"{kaputt")
    c.note("operator.status", "claude-a", b'["liste"]')
    c.note("operator.status", None, b'{"doing": "x"}')
    assert c.replay() == []


def test_forget_nach_leave():
    c = BoardCache()
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    c.note("operator.activity", "claude-a", b'{"lines": []}')
    c.note("operator.status", "deepseek-b", b'{"doing": "y"}')
    c.forget("claude-a")
    assert [json.loads(p)["op"] for _t, p in c.replay()] == ["deepseek-b"]


def test_zu_grosses_paket_wird_nicht_geschickt():
    c = BoardCache()
    c.note("operator.status", "claude-a", json.dumps({"doing": "x" * 20_000}).encode())
    assert c.replay() == []


def test_replay_to_nur_an_den_neuen_teilnehmer():
    c = BoardCache()
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    c.note("operator.activity", "claude-a", b'{"lines": ["a"]}')
    room = _Room()
    n = asyncio.run(c.replay_to(room, "host-x"))
    assert n == 2
    assert all(m["to"] == ["host-x"] for m in room.local_participant.sent)
    assert {m["topic"] for m in room.local_participant.sent} == {"operator.status", "operator.activity"}


# ---- letzte echte Änderung (Produktentscheidung 20.10.): Wiederholungen zählen nicht als Aktivität ---- #
def _st(c):
    return next(json.loads(p) for t, p in c.replay() if t == "operator.status")


def test_wiederholung_gleicher_inhalt_behaelt_aenderungszeit():
    clk = _Clock()
    c = BoardCache(clock=clk)
    pkt = {"sub": "Mac: A", "doing": "Tests", "open": [], "done": [], "state": "leerlauf"}
    c.note("operator.status", "op1", json.dumps(pkt).encode())
    clk.t = 700.0   # CLI wiederholt den Zustand alle 10 Min.
    c.note("operator.status", "op1", json.dumps(pkt).encode())
    clk.t = 710.0
    st = _st(c)
    assert st["age_s"] == 10.0 and st["chg_age_s"] == 610.0


def test_zustandswechsel_bei_gleichem_board_ist_eine_aenderung():
    clk = _Clock()
    c = BoardCache(clock=clk)
    pkt = {"sub": "Mac: A", "doing": "Tests", "open": [], "done": [], "state": "arbeitet"}
    c.note("operator.status", "op1", json.dumps(pkt).encode())
    clk.t = 400.0
    c.note("operator.status", "op1", json.dumps({**pkt, "state": "leerlauf"}).encode())
    clk.t = 405.0
    st = _st(c)
    assert st["age_s"] == 5.0 and "chg_age_s" not in st   # fehlt = gleich age_s


def test_board_aenderung_und_haupt_board_ohne_sub():
    clk = _Clock()
    c = BoardCache(clock=clk)
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    clk.t = 300.0
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    clk.t = 301.0
    assert _st(c)["chg_age_s"] == 201.0
    c.note("operator.status", "claude-a", b'{"doing": "y"}')
    clk.t = 302.0
    assert "chg_age_s" not in _st(c)


def test_aenderungszeit_uebersteht_neustart_und_rueckkehr():
    clk, wall = _Clock(), _Clock()
    wall.t = 5000.0
    c = BoardCache(clock=clk, wall=wall)
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    clk.t, wall.t = 400.0, 5300.0
    c.note("operator.status", "claude-a", b'{"doing": "x"}')
    snap = c.to_dict()
    c2 = BoardCache(clock=clk, wall=wall)
    c2.load_dict(snap)
    clk.t, wall.t = 410.0, 5310.0
    assert _st(c2)["chg_age_s"] == 310.0
    c2.forget("claude-a")
    c2.back("claude-a")
    assert _st(c2)["chg_age_s"] == 310.0


def test_feed_wiederholung_traegt_alter_der_letzten_neuen_zeile():
    clk = _Clock()
    c = BoardCache(clock=clk)
    c.note("operator.activity", "claude-a", json.dumps({"lines": ["10:00:00 Bash: Tests"]}).encode())
    clk.t = 400.0   # gleicher Schnappschuss erneut: keine neue Zeile
    c.note("operator.activity", "claude-a", json.dumps({"lines": ["10:00:00 Bash: Tests"]}).encode())
    clk.t = 410.0
    act = next(json.loads(p) for t, p in c.replay() if t == "operator.activity")
    assert act["age_s"] == 10.0 and act["chg_age_s"] == 310.0
    c.note("operator.activity", "claude-a", json.dumps({"lines": ["10:00:00 Bash: Tests", "10:05:10 Edit: x"]}).encode())
    clk.t = 412.0
    act = next(json.loads(p) for t, p in c.replay() if t == "operator.activity")
    assert "chg_age_s" not in act
