"""answered_owner_voice (Karte XXXXXXXX, Produktentscheidung 10.11. Board #21/#24, Vertrag Team 20.11.): das gesprochene Ja des
signierten Besitzers kommt beim Fragenden prüfbar an. Additiv: answered_owner_signed bleibt reiner Klick. Gegenproben
zu Ilka' sechs Punkten: eigene Spur, Echo, Bindung an rev/Frage, eindeutig, strenge Abnehmer, jede Prüfung einzeln."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import bridge, kanban_live
from agent.decisions import OWNER_VOICE_ECHO_S, OWNER_VOICE_SETTLE_S, shown_key
from agent.delta2.board import VoiceTurn

from .test_delta2_board import HUMAN, OP, _board, _Room, _rpc, _settle


class _Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def _no_kanban(monkeypatch):
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)
    monkeypatch.setenv("VOICEHOOK_OWNER_VOICE", "1")


@pytest.mark.parametrize("val", ["", "0", "true", "yes", " 1"])
def test_schalter_aus_feld_bleibt_false(monkeypatch, val):
    monkeypatch.setenv("VOICEHOOK_OWNER_VOICE", val)
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    assert b.hub.owner_voice_on is False
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].state == "decided" and b.hub.board.items[did].answered_owner_voice is False


def _rig(*questions: str):
    """Board mit Karten, angelegt bei wall=1000; danach steht die Uhr 10 s später (Karte ist „gesehen“)."""
    room = _Room()
    b = _board(room)
    wall, mono = _Clock(1000.0), _Clock(500.0)
    b.hub.board.wall = wall
    ids = [asyncio.run(_rpc(b, question=q))["id"] for q in questions]
    wall.t += 10.0
    vt = VoiceTurn(b.hub, mono=mono)
    return room, b, vt, ids, wall, mono


def _say(vt: VoiceTurn, text: str, who: str | None = HUMAN) -> str | None:
    vt.user_started(HUMAN)
    vt.heard(who)
    return vt.decide(text)


def _sent_to_op(room: _Room) -> list[dict]:
    return [o for t, o, d in room.sent if t == "operator.decision" and d == [OP]]


def test_besitzer_sagt_ja_mit_nummer_gilt_wie_klick():
    room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")

    async def run() -> dict:
        assert _say(vt, "Ja zu Nummer 1")
        await _settle(b)
        return _sent_to_op(room)[-1]

    ev = asyncio.run(run())                                          # so, wie es beim Fragenden ankommt
    it = b.hub.board.items[did]
    assert it.state == "decided" and it.answered_owner_voice is True
    assert ev["answered_via"] == "voice" and ev["answered_owner_voice"] is True
    assert ev["answered_owner_signed"] is False                     # signed bleibt reiner Klick
    out = bridge.decision_event(ev)
    assert out["answered_owner_voice"] is True and out["answered_via"] == "voice"


# ---- Punkt 2: Echo ------------------------------------------------------------------------------
def test_echo_bot_liest_sag_ja_vor_mikro_nimmt_es_auf():
    """Ilka' Gegenprobe: Delta sagt „Karte 1, sag ja oder nein“, das Mikro nimmt das „ja“ auf, während Delta spricht."""
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    vt.agent_state("speaking")
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


@pytest.mark.parametrize("gap,ok", [(0.2, False), (OWNER_VOICE_ECHO_S - 0.01, False), (OWNER_VOICE_ECHO_S + 0.01, True)])
def test_echo_kurz_nach_deltas_satzende(gap, ok):
    _room, b, vt, (did,), _w, mono = _rig("Deploy jetzt?")
    vt.agent_state("speaking")
    vt.agent_state("listening")
    mono.t += gap
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is ok


def test_delta_spricht_in_den_laufenden_turn_hinein():
    _room, b, vt, (did,), _w, mono = _rig("Deploy jetzt?")
    vt.user_started(HUMAN)
    vt.heard(HUMAN)
    vt.reset()                       # wie worker: agent_state speaking -> reset, dann agent_state
    vt.agent_state("speaking")
    vt.agent_state("listening")
    mono.t += 10
    vt.heard(HUMAN)
    assert vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_ohne_belegten_sprechbeginn_nie():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    vt.heard(HUMAN)
    assert vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_zweiter_ansatz_waehrend_delta_spricht_haftet():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    vt.user_started(HUMAN)
    vt.agent_speaking = True         # Delta setzt an, ohne dass reset lief (Zustand direkt gesetzt)
    vt.user_started(HUMAN)
    vt.agent_speaking = False
    vt.heard(HUMAN)
    assert vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


# ---- Punkt 3: Bindung an rev und Frage ----------------------------------------------------------
def test_karte_aendert_sich_zwischen_sprechbeginn_und_ja():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    vt.user_started(HUMAN)
    asyncio.run(_rpc(b, id=did, question="Deploy jetzt und Datenbank leeren?"))
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    it = b.hub.board.items[did]
    assert it.answered_owner_voice is not True


def test_karte_kurz_vor_dem_sprechbeginn_geaendert():
    _room, b, vt, (did,), wall, _m = _rig("Deploy jetzt?")
    asyncio.run(_rpc(b, id=did, question="Deploy jetzt auf staging?"))
    wall.t += OWNER_VOICE_SETTLE_S - 0.5
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_frisch_angelegte_karte_zaehlt_noch_nicht():
    room = _Room()
    b = _board(room)
    b.hub.board.wall = _Clock(1000.0)
    did = asyncio.run(_rpc(b, question="Deploy jetzt?"))["id"]
    vt = VoiceTurn(b.hub, mono=_Clock(500.0))
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


# ---- Punkt 4: eindeutig ---------------------------------------------------------------------------
def test_nacktes_ja_bei_zwei_karten_nie():
    _room, b, vt, (d1, d2), _w, _m = _rig("Deploy jetzt?", "Merge jetzt?")
    b.hub.note_card_read(1)          # Delta hat Karte 1 vorgelesen: Bezug
    _say(vt, "Ja")
    for d in (d1, d2):
        assert b.hub.board.items[d].answered_owner_voice is not True


def test_mit_genannter_nummer_bei_zwei_karten_gilt():
    _room, b, vt, (d1, d2), _w, _m = _rig("Deploy jetzt?", "Merge jetzt?")
    assert _say(vt, "Ja zu Nummer 2")
    assert b.hub.board.items[d2].answered_owner_voice is True
    assert b.hub.board.items[d1].state == "open"


# ---- Punkt 1/5: Sprecher, Besitzer, sensitiv, alter Worker -------------------------------------
def test_sprecher_unbekannt_nie():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    _say(vt, "Ja zu Nummer 1", who=None)
    assert b.hub.board.items[did].answered_owner_voice is not True


def test_sensitive_karte_nein_per_stimme_ohne_owner_voice():
    _room, b, vt, (did,), _w, _m = _rig("Soll ich die Datenbank löschen?")
    assert _say(vt, "Nein zu Nummer 1")
    it = b.hub.board.items[did]
    assert it.state == "decided" and it.verdict == "no" and it.answered_owner_voice is False


def test_alter_worker_ohne_beleg_immer_false():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    b.hub.owner_voice_on = False
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_zuruecknehmen_loescht_das_feld():
    _room, b, vt, (did,), _w, _m = _rig("Deploy jetzt?")
    assert _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is True
    vt.heard(HUMAN)
    assert vt.decide("Stimmt nicht.")
    it = b.hub.board.items[did]
    assert it.state == "open" and it.answered_owner_voice is None and it.origin() == {}


# ---- Punkt 5: Abnehmer streng ---------------------------------------------------------------------
@pytest.mark.parametrize("val", ["true", 1, "1", [1], None, False])
def test_bridge_nur_echtes_true(val):
    ev = bridge.decision_event({"id": "d", "number": 1, "verdict": "yes", "answered_by": "delta_voice",
                                "answered_via": "voice", "answered_owner_voice": val})
    assert ev["answered_owner_voice"] is False


def test_bridge_klick_mit_owner_voice_true_bleibt_false():
    ev = bridge.decision_event({"id": "d", "number": 1, "verdict": "yes", "answered_by": "owner",
                                "answered_via": "click", "answered_owner_voice": True, "answered_owner_signed": True})
    assert ev["answered_owner_voice"] is False and ev["answered_owner_signed"] is True


def test_origin_klick_nie_owner_voice():
    _room, b, _vt, (did,), _w, _m = _rig("Deploy jetzt?")
    it = b.hub.board.items[did]
    it.state, it.verdict, it.answered_by, it.answered_via, it.answered_owner_voice = \
        "decided", "yes", "owner", "click", True
    assert it.origin()["answered_owner_voice"] is False


# ---- Punkt 6 (Teil Unit): jede Prüfung einzeln ----------------------------------------------------
def _good(b, did):
    it = b.hub.board.items[did]
    turn = {"certain": True, "speaker": HUMAN, "echo": False, "start": 1010.0,
            "cards": {did: shown_key(it)}}
    return it, 1, 1, HUMAN, turn


@pytest.mark.parametrize("mut", [
    "aus", "unsicher", "anderer_sprecher", "echo", "echo_fehlt", "rev", "frage", "start_fehlt", "start_bool",
    "zu_frisch", "mehrdeutig", "kein_besitzer", "kein_auth", "nicht_signiert", "click_only", "sensitiv",
])
def test_jede_pruefung_einzeln(mut):
    _room, b, _vt, (did,), _w, _m = _rig("Deploy jetzt?")
    it, cmd, n_open, spk, turn = _good(b, did)
    assert b.hub._owner_voice(it, cmd, n_open, spk, turn) is True     # Ausgangslage gilt
    if mut == "aus":
        b.hub.owner_voice_on = False
    elif mut == "unsicher":
        turn["certain"] = 1
    elif mut == "anderer_sprecher":
        turn["speaker"] = "gast"
    elif mut == "echo":
        turn["echo"] = True
    elif mut == "echo_fehlt":
        del turn["echo"]
    elif mut == "rev":
        turn["cards"][did] = (it.rev + 1, *shown_key(it)[1:])
    elif mut == "frage":
        turn["cards"][did] = (it.rev, "anders?", *shown_key(it)[2:])
    elif mut == "start_fehlt":
        turn["start"] = None
    elif mut == "start_bool":
        turn["start"] = True
    elif mut == "zu_frisch":
        turn["start"] = it.created + OWNER_VOICE_SETTLE_S - 0.1
    elif mut == "mehrdeutig":
        cmd, n_open = None, 2
    elif mut == "kein_besitzer":
        b.room.remote_participants[HUMAN].attributes = {"vh.name": "Inhaber"}
    elif mut == "kein_auth":
        b.hub.voice_auth = lambda _s: (False, "x")
    elif mut == "nicht_signiert":
        b.hub._signed_owner = lambda _s: False      # voice_auth ok, aber kein signierter Besitzer dieses Kontos
    elif mut == "click_only":
        it.click_only = True
    elif mut == "sensitiv":
        it.question = "Mail an den Kunden senden?"
        turn["cards"][did] = shown_key(it)
    assert b.hub._owner_voice(it, cmd, n_open, spk, turn) is False


def test_turn_ist_kein_dict():
    _room, b, _vt, (did,), _w, _m = _rig("Deploy jetzt?")
    it, cmd, n_open, spk, _turn = _good(b, did)
    for bad in (None, [], "x", SimpleNamespace(certain=True)):
        assert b.hub._owner_voice(it, cmd, n_open, spk, bad) is False


def test_delta_setzt_an_ohne_reset_turn_zaehlt_nicht():
    """agent_state allein (ohne reset): spricht Delta in einen begonnenen Turn hinein, ist er Echo-verdächtig."""
    _room, b, vt, (did,), _w, mono = _rig("Deploy jetzt?")
    vt.user_started(HUMAN)
    vt.agent_state("speaking")
    vt.agent_state("listening")
    mono.t += 10
    vt.heard(HUMAN)
    assert vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_board_decide_setzt_das_feld_immer_zurueck():
    """Nur Hub._owner_voice setzt True; jede neue Entscheidung über Board.decide beginnt bei None."""
    _room, b, _vt, (did,), _w, _m = _rig("Deploy jetzt?")
    it = b.hub.board.items[did]
    it.answered_owner_voice = True
    got, kind = b.hub.board.decide(did, "yes", None, HUMAN, "Inhaber", "voice", answered_by="delta_voice")
    assert kind == "decided" and got.answered_owner_voice is None and got.origin()["answered_owner_voice"] is False


# ---- Zweitreview (High-Effort) F1-F6: Gegenproben ---------------------------------------------------
def _rig2(*reqs):
    room = _Room()
    b = _board(room)
    wall, mono = _Clock(1000.0), _Clock(500.0)
    b.hub.board.wall = wall
    ids = [asyncio.run(_rpc(b, **r))["id"] for r in reqs]
    wall.t += 10.0
    return b, VoiceTurn(b.hub, mono=mono), ids, wall, mono


def test_f1_empfehlung_wechselt_nach_sprechbeginn():
    b, vt, (did,), _w, _m = _rig2({"question": "Welche Variante?", "options": ["Variante Alpha", "Variante Beta"],
                                   "recommend": 0})
    vt.user_started(HUMAN)
    asyncio.run(_rpc(b, id=did, recommend=1))
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is not True


def test_f1_empfehlung_kurz_vorher_gewechselt():
    b, vt, (did,), wall, _m = _rig2({"question": "Welche Variante?", "options": ["Variante Alpha", "Variante Beta"],
                                     "recommend": 0})
    asyncio.run(_rpc(b, id=did, recommend=1))
    wall.t += OWNER_VOICE_SETTLE_S - 0.5
    _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is not True


@pytest.mark.parametrize("text", ["vorhandenen Zugang nutzen", "Anders: erst morgen"])
def test_f2_ohne_gesagte_nummer_bei_zwei_karten(text):
    b, vt, (d1, d2), _w, _m = _rig2({"question": "Welcher Zugang?", "options": ["vorhandenen Zugang nutzen",
                                                                              "neuen Zugang anlegen"]},
                                    {"question": "Merge jetzt?"})
    b.hub.note_card_read(1)
    _say(vt, text)
    for d in (d1, d2):
        assert b.hub.board.items[d].answered_owner_voice is not True


def test_f3_echo_segment_ohne_sprechbeginn():
    b, vt, (did,), _w, mono = _rig2({"question": "Deploy jetzt?"})
    vt.reset()
    vt.agent_state("speaking")
    vt.heard(HUMAN)                  # Deltas eigener Satz als Final, ohne Sprechbeginn
    vt.agent_state("listening")
    mono.t += 5
    vt.user_started(HUMAN)
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_f3_segment_kurz_nach_deltas_satzende():
    b, vt, (did,), _w, mono = _rig2({"question": "Deploy jetzt?"})
    vt.agent_state("speaking")
    vt.agent_state("listening")
    mono.t += OWNER_VOICE_ECHO_S + 0.5
    vt.user_started(HUMAN)
    vt.agent_quiet_at = mono.t - 0.1   # Delta sprach noch einmal kurz (Zustand direkt gesetzt)
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_f4_zweite_karte_mitten_im_turn_geloescht():
    b, vt, (d1, d2), _w, _m = _rig2({"question": "Deploy jetzt?"}, {"question": "Merge jetzt?"})
    b.hub.note_card_read(1)
    vt.user_started(HUMAN)
    asyncio.run(_rpc(b, id=d2, delete=True))
    vt.heard(HUMAN)
    vt.decide("Ja")
    assert b.hub.board.items[d1].answered_owner_voice is not True


def test_f5_hintergrund_wechselt_nach_sprechbeginn():
    b, vt, (did,), _w, _m = _rig2({"question": "Weiter?", "context": "Bei Ja: Tests laufen lassen"})
    vt.user_started(HUMAN)
    asyncio.run(_rpc(b, id=did, context="Bei Ja: Rundmail an alle Kunden"))
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is not True


@pytest.mark.parametrize("start", [None, "gast-anna"])
def test_f6_sprecher_beim_beginn_anders_oder_unbekannt(start):
    b, vt, (did,), _w, _m = _rig2({"question": "Deploy jetzt?"})
    vt.user_started(start)
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_f6_eingang_wechselt_im_selben_turn():
    b, vt, (did,), _w, _m = _rig2({"question": "Deploy jetzt?"})
    vt.user_started(HUMAN)
    vt.user_started("gast-anna")
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_ein_ja_mit_einer_karte_und_bezug_gilt():
    """Positivkontrolle zu F2/F4: genau eine offene Karte, Delta hat sie vorgelesen, nacktes Ja zählt."""
    b, vt, (did,), _w, _m = _rig2({"question": "Deploy jetzt?"})
    b.hub.note_card_read(1)
    _say(vt, "Ja")
    assert b.hub.board.items[did].answered_owner_voice is True


def test_echo_beim_sprechbeginn_auch_wenn_das_final_spaeter_kommt():
    """Sprechbeginn kurz nach Deltas Satzende, das STT-Final kommt erst nach dem Fenster: der Beginn entscheidet."""
    b, vt, (did,), _w, mono = _rig2({"question": "Deploy jetzt?"})
    vt.agent_state("speaking")
    vt.agent_state("listening")
    mono.t += 0.5
    vt.user_started(HUMAN)
    mono.t += OWNER_VOICE_ECHO_S + 1
    vt.heard(HUMAN)
    vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


_SVG_A = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60">'
          '<rect x="5" y="5" width="50" height="30" fill="currentColor"/></svg>')
_SVG_B = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60">'
          '<rect x="60" y="5" width="50" height="30" fill="currentColor"/></svg>')


def test_grafik_getauscht_nach_sprechbeginn(caplog):
    """Review #1003: die Grafik gehört zum Gezeigten; wird sie getauscht, ergibt es karte_geaendert."""
    import logging

    b, vt, (did,), _w, _m = _rig2({"question": "Variante wie im Bild?", "graphic": _SVG_A})
    vt.user_started(HUMAN)
    asyncio.run(_rpc(b, id=did, graphic=_SVG_B))
    assert b.hub.board.items[did].rev == 1                    # rev bleibt, nur die Grafik wechselt
    vt.heard(HUMAN)
    with caplog.at_level(logging.INFO, logger="voicehook.decisions"):
        vt.decide("Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False
    assert any("owner_voice" in r.getMessage() and "grund=karte_geaendert" in r.getMessage() for r in caplog.records)


def test_grafik_kurz_vorher_getauscht():
    b, vt, (did,), wall, _m = _rig2({"question": "Variante wie im Bild?", "graphic": _SVG_A})
    asyncio.run(_rpc(b, id=did, graphic=_SVG_B))
    wall.t += OWNER_VOICE_SETTLE_S - 0.5
    _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is False


def test_gleiche_grafik_stoert_nicht():
    b, vt, (did,), _w, _m = _rig2({"question": "Variante wie im Bild?", "graphic": _SVG_A})
    _say(vt, "Ja zu Nummer 1")
    assert b.hub.board.items[did].answered_owner_voice is True
