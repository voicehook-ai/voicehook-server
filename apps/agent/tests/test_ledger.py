"""Buchhaltung je Agent (ledger.py, SS2kwgDK, Format v1 mit Team 11.11.)."""
import json
from types import SimpleNamespace

import pytest

from agent import ledger
from agent.ledger import Ledger

OP = "remo-devbox-b394"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _led():
    c = Clock()
    return Ledger(clock=c), c


def test_frischer_agent_hat_keine_luecken_erstpaket_immer():
    led, _c = _led()
    led.joined(OP)
    pkt = led.packet(OP, 0)
    assert pkt["v"] == 1 and pkt["items"] == [] and pkt["agent"] == OP
    assert set(pkt["thresholds"]) == {"board_stale_s", "unanswered_turn_s", "question_not_decide_s",
                                      "waiting_without_card_s"}
    assert led.due(OP, pkt)                            # F4: erstes Paket je Worker-Lauf immer, auch leer
    assert not led.due(OP, led.packet(OP, 0))


def test_board_stale_und_selbst_schliessen():
    led, c = _led()
    led.board(OP, waiting=False)
    c.t += 601
    (it,) = led.items(OP, 0)
    assert it["id"] == f"board_stale:{OP}" and it["kind"] == "board_stale" and it["ref"] == OP
    assert "10 min" in it["hint"]
    led.board(OP, waiting=False)                       # neues Board: Lücke zu
    assert led.items(OP, 0) == []


def test_unbeantwortete_weitergabe_bis_say():
    led, c = _led()
    led.board(OP, waiting=False)
    led.routed(OP, "dr-abc")
    c.t += 119
    assert led.items(OP, 0) == []
    c.t += 2
    (it,) = led.items(OP, 0)
    assert it["id"] == "unanswered_turn:dr-abc" and it["ref"] == "dr-abc"
    led.answered(OP)
    assert led.items(OP, 0) == []


def test_rueckfrage_aus_question_check_bis_decide_und_bleibt_zu():
    """Review #957 F1/F2: Quelle nur question_check; nach decide bleibt die id zu, auch wenn die
    Rückfrage (gleiche Meldung) weiter offen gemeldet wird."""
    led, c = _led()
    led.board(OP, waiting=False)
    qs = [("q1a2b3c4d", c.t)]
    c.t += 59
    assert led.items(OP, 0, qs) == []
    c.t += 2
    (it,) = led.items(OP, 0, qs)
    assert it["id"] == "question_not_decide:q1a2b3c4d" and it["ref"] == "q1a2b3c4d"
    assert led.items(OP, 1, qs) == []                  # offene Entscheidung: zu
    led.decided(OP, ["q1a2b3c4d"])
    c.t += 200
    assert led.items(OP, 0, qs) == []                  # bleibt zu (F1)
    assert led.items(OP, 0, qs + [("q9", c.t - 100)])[0]["ref"] == "q9"   # neue Rückfrage zählt


def test_decide_schliesst_auch_weitergabe():
    led, c = _led()
    led.board(OP, waiting=False)
    led.routed(OP, "dr-1")
    c.t += 200
    assert [i["kind"] for i in led.items(OP, 0)] == ["unanswered_turn"]
    led.decided(OP)
    assert led.items(OP, 0) == []                      # F7


def test_sofort_neu_rechnen_bei_say_decide_board():
    led, _c = _led()
    hits = []
    led.on_change = lambda: hits.append(1)
    led.board(OP, waiting=True)
    led.routed(OP, "dr-1")
    led.answered(OP)
    led.decided(OP)
    led.board(OP, waiting=False)
    assert len(hits) == 3                              # say mit Weitergabe, decide, wartet -> nicht mehr


def test_wartet_ohne_karte_nur_ohne_offene_entscheidung():
    led, c = _led()
    led.board(OP, waiting=True)
    c.t += 61
    assert [i["kind"] for i in led.items(OP, 0)] == ["waiting_without_card"]
    assert led.items(OP, 1) == []                      # offene Karte: kein Eintrag
    led.board(OP, waiting=False)
    assert led.items(OP, 0) == []


def test_hints_ohne_inhalte_und_ref_nur_id():
    led, c = _led()
    led.routed(OP, "dr-1")
    led.board(OP, waiting=True)
    c.t += 700
    for it in led.items(OP, 0, [("q1", c.t - 300)]):
        assert len(it["hint"]) < 120 and it["hint"].count(".") == 1
        assert " " not in it["ref"]


def test_senden_nur_bei_aenderung_gedrosselt_leer_sofort():
    led, c = _led()
    led.board(OP, waiting=False)
    assert led.due(OP, led.packet(OP, 0))               # Erstpaket (leer)
    led.routed(OP, "dr-1")
    c.t += 121
    assert led.due(OP, led.packet(OP, 0))               # erste Lücke
    assert not led.due(OP, led.packet(OP, 0))           # gleiche Menge: nichts
    led.routed(OP, "dr-2")
    c.t += 121                                          # dr-2 reif, aber erst ...
    c.t -= 100
    assert not led.due(OP, led.packet(OP, 0))           # ... 21 s nach dem letzten Paket: gedrosselt
    c.t += 100
    assert led.due(OP, led.packet(OP, 0))               # >= 60 s: geht raus
    led.answered(OP)
    c.t += 1
    empty = led.packet(OP, 0)
    assert empty["items"] == [] and led.due(OP, empty)  # leer werden: sofort


def test_schwellen_per_env(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LEDGER_BOARD_STALE_S", "30")
    monkeypatch.setenv("VOICEHOOK_LEDGER_UNANSWERED_S", "kaputt")
    th = ledger.thresholds()
    assert th["board_stale_s"] == 30 and th["unanswered_turn_s"] == 120


# ---- Relay: Ereignisse kommen an -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_relay_notiert_board_aktivitaet_weitergabe_und_say():
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import _relay

    agent, h, cl = await _relay(owner=True)
    led = agent.operator_ledger

    def pkt(data: dict):
        return SimpleNamespace(data=json.dumps(data).encode(), participant=SimpleNamespace(identity=cl))

    await h.on_status(pkt({"doing": "baut", "state": "frage"}))
    assert led.books[cl].board_at is not None and led.books[cl].waiting_at is None     # F3: frage zählt nicht
    await h.on_status(pkt({"doing": "baut", "wait_state": "waiting"}))
    assert led.books[cl].waiting_at is not None
    tools = {t.id: t for t in make_tools({"agent": agent})}
    assert await tools["ask_agent"](question="Wie weit ist der Export?", to="Claude") == "Gebe ich an Claude weiter."
    assert len(led.books[cl].routed) == 1
    await h.on_say(pkt({"text": "Der Export ist fertig.", "seq": 1}))
    assert led.books[cl].routed == {}


def test_erledigte_ids_ueber_der_grenze_faellt_die_aelteste_gezaehlt(caplog):
    """Review #957: closed.pop() nahm ein beliebiges Element; jetzt fällt die älteste, gezählt und geloggt."""
    import logging

    caplog.set_level(logging.INFO, logger="voicehook.ledger")
    led, _c = _led()
    led.decided("op1", [f"q{i}" for i in range(ledger.CLOSED_KEEP)])
    led.decided("op1", ["q0"])                       # wieder erledigt: wird zur jüngsten
    led.decided("op1", ["neu-1", "neu-2"])
    b = led.book("op1")
    assert len(b.closed) == ledger.CLOSED_KEEP and b.closed_dropped == 2
    assert "q1" not in b.closed and "q2" not in b.closed      # die beiden ältesten
    assert {"q0", "q3", "neu-1", "neu-2"} <= set(b.closed)
    assert any("erledigte ids gekappt n=2 gesamt=2" in r.getMessage() for r in caplog.records)


# ---- vh.ledger_counts (Vertrag Team 19.11.): Anzahl offener Posten an die Seite, nur an den Besitzer ----
def _p(ident, **attrs):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, kind=0, attributes=attrs)


def test_empfaenger_nur_besitzer_nie_gast_oder_agent():
    parts = [_p("host-oli", **{"vh.owner": "1"}), _p("gast-anna"), _p("claude-1", **{"vh.role": "agent", "vh.owner": "1"}),
             _p("voice-ai-x", **{"vh.owner": "1"})]
    assert ledger.owner_humans(parts) == ["host-oli"]


def test_zahlen_ohne_inhalt_nur_bei_aenderung_und_null_raeumt_ab():
    led, c = _led()
    pkt = {"items": [{"id": "unanswered_turn:t-geheim", "kind": "unanswered_turn", "ref": "t-geheim", "since": 5.0,
                      "hint": "Weitergegebene Frage …"}, {"id": "board_stale:op1", "kind": "board_stale"}]}
    assert ledger.counts_due(led, "op1", {"items": []}, ["host-oli"]) is None      # Ausgangszustand: nichts
    pl = ledger.counts_due(led, "op1", pkt, ["host-oli"])
    assert pl == {"v": 1, "agent": "op1", "n": 2, "kinds": ["board_stale", "unanswered_turn"]}
    assert "geheim" not in json.dumps(pl) and "since" not in pl and "hint" not in json.dumps(pl)
    assert ledger.counts_due(led, "op1", pkt, ["host-oli"]) is None                 # gleich: nichts
    assert ledger.counts_due(led, "op1", pkt, ["host-oli", "host-2"]) is not None   # neuer Besitzer: einmal
    assert ledger.counts_due(led, "op1", {"items": []}, ["host-oli"])["n"] == 0     # leer: n=0, Anzeige weg
    led.left("op1")
    assert "op1" not in led._counts


def test_ohne_besitzer_im_raum_nichts_und_spaeter_nachgeholt():
    led, _c = _led()
    pkt = {"items": [{"id": "board_stale:op1", "kind": "board_stale"}]}
    assert ledger.counts_due(led, "op1", pkt, []) is None
    assert ledger.counts_due(led, "op1", pkt, ["host-oli"])["n"] == 1


def test_beide_worker_senden_zahlen():
    import inspect

    from agent import worker
    from agent.delta2 import books

    for src in (inspect.getsource(worker.entrypoint), inspect.getsource(books.Books.tick)):
        assert "owner_humans(" in src and "counts_due(" in src and "COUNTS_TOPIC" in src


def test_alter_worker_besitzer_reconnect_verdrahtet():
    import inspect

    from agent import worker

    src = inspect.getsource(worker.entrypoint)
    assert 'ctx.room.on("participant_connected", lambda p: _ledger_owner_connected(p))' in src
    assert "ledger_mod.on_owner_connected(" in src
