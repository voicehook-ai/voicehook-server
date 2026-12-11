"""Konto-Kanban K1: Speicher und Zustandsautomat (kanban_store.py).

Jede Regel aus docs/design/kanban-konto.md Abschnitt 13, 14, 22 bis 29 hat hier einen Test,
jeweils mit Positivkontrolle (der erlaubte Fall geht durch, der verbotene nicht)."""

from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from agent import board, boardcache, decisions
from agent import kanban_store as ks

ACC = "acc-1"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")
# Eigene Agenten des Konto-Inhabers: owner_agent setzt nur der Server (K2/K3), Standard False.
DEV2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
DEV3 = ks.Actor("agent", "dev-3", "dev-3", "cli", owner_agent=True)
HELP = ks.Actor("helper", "h\nstrategie", "Strategie", "relay", owner_agent=True)
SYS = ks.Actor("system", "", "", "api")
# Agent eines Gastes im selben Call (Einladung eines anderen Teilnehmers), Schnittstellen 10d.
GAST = ks.Actor("agent", "gast-bot", "gast-bot", "cli")
GAST_HELP = ks.Actor("helper", "h\ngast", "Gast-Helfer", "relay")
GUEST = ks.Actor("guest", "gast", "Gast", "click")
CLICK = ks.origin("owner", "click", "Inhaber")       # Herkunft ist Pflicht (Runde 3, fail-closed)


def _seen(*a, **kw):
    return ks.seen(*a, owner_agent=True, **kw)


def _ond(*a, **kw):
    return ks.on_decision(*a, owner_agent=True, **kw)


@pytest.fixture(autouse=True)
def _ohne_hoerer():
    yield
    ks.unsubscribe_all()


def _new(title="voicehook CLI: dev-2 baut task pick und task done.", who=None, **kw):
    return ks.create_card(ACC, title, actor=OWNER, assignee=who, **kw)


def _code(exc) -> tuple[int, str]:
    return exc.value.code, exc.value.error


# --- Speicher -----------------------------------------------------------------------------

def test_db_unter_state_dir_wal_0600():
    _new()
    p = ks.db_path()
    assert p.parent == ks.Path(os.environ["VOICEHOOK_STATE_DIR"])
    assert p.name == "kanban.sqlite"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    conn = sqlite3.connect(str(p))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"kanban_card", "kanban_event", "kanban_decision", "kanban_agent", "kanban_state",
            "kanban_pending"} <= tables


def test_zustaende_seed_und_erweiterbar():
    keys = [s["key"] for s in ks.states()]
    assert keys == ["beauftragt", "in_arbeit", "wartet", "beendet"]
    fertig = ks.states()[-1]
    assert (fertig["label"], fertig["label_en"]) == ("Fertig", "Done")        # 10c
    assert set(fertig) == {"key", "order", "group", "label", "label_en", "needs"}
    ks.add_state("pruefung", order=35, group="work", label_de="In Prüfung", label_en="Review")
    assert "pruefung" in [s["key"] for s in ks.states()]
    c = _new()
    card, _ = ks.transition(ACC, c["nr"], {"type": "move", "state": "pruefung"}, OWNER)
    assert card["state"] == "pruefung"
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "move", "state": "gibtsnicht"}, OWNER)
    assert _code(e) == (422, "invalid_value")


def test_nummer_je_konto_fortlaufend_nie_wiederverwendet():
    a = _new("Erste Aufgabe für die Preisseite anlegen.")
    b = _new("Zweite Aufgabe für das Handymenü anlegen.")
    assert (a["nr"], b["nr"]) == (1, 2)
    ks.delete_card(ACC, b["nr"])
    c = _new("Dritte Aufgabe für den Rückruf anlegen.")
    assert c["nr"] == 3
    other = ks.create_card("acc-2", "Andere Konto Aufgabe hier.", actor=OWNER)
    assert other["nr"] == 1
    with pytest.raises(ks.KanbanError) as e:
        ks.get_card(ACC, 2)
    assert _code(e) == (404, "unknown_card")


def test_ueberlebt_neue_verbindung_und_kein_raumbezug():
    c = _new(source={"wording": "Pass auf, dev-2, bau task pick.", "at": 1.0, "room": "r1"})
    ks._reset_for_tests()
    card = ks.get_card(ACC, c["nr"])
    assert card["source"]["wording"] == "Pass auf, dev-2, bau task pick."


def test_texte_gescrubbt_und_zu_lang_422():
    c = _new("Token setzen: token=abcdef123456 im Deploy.")
    assert "abcdef123456" not in c["title"]
    with pytest.raises(ks.KanbanError) as e:
        _new("x" * (board.ITEM_MAX + 1))
    assert _code(e) == (422, "invalid_value")
    ok = _new(source={"wording": "w " * (decisions.CONTEXT_MAX // 2), "at": 1.0})
    assert ok["source"]["wording"]


def test_wording_nur_an_context_max_gekuerzt():
    """kanban-schnittstellen.md 10.1: wording wird nur an decisions.CONTEXT_MAX gekürzt."""
    long = "Pass auf, dev-2, " + "bau das bitte so. " * 200
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", wording=long))
    w = ks.get_card(ACC, r["nr"])["source"]["wording"]
    assert len(w) == decisions.CONTEXT_MAX and long.startswith(w)
    short = ks.propose(ACC, "r", _prop("Rückruf: Testnummer im Konto hinterlegen und prüfen.",
                                       wording="Pass auf, Rückruf."))
    assert ks.get_card(ACC, short["nr"])["source"]["wording"] == "Pass auf, Rückruf."   # Positivkontrolle


def test_card_form_wie_schnittstelle():
    c = _new()
    assert set(c) >= {"nr", "title", "state", "marks", "open_decisions", "assignee", "picked",
                      "eta", "last", "points", "source", "decisions", "proof", "closed",
                      "done_card", "topic_key", "version", "updated_at"}
    assert c["state"] == "beauftragt" and c["marks"] == [] and c["open_decisions"] == 0


def test_verlauf_jede_aenderung_mit_zeit_akteur_von_nach():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick", "eta": "15:30"}, DEV2, now=100.0)
    ev = ks.events(ACC, c["nr"])
    assert [e["action"] for e in ev] == ["created", "picked"]
    pick = ev[-1]
    assert pick["at"] == 100.0 and pick["actor_kind"] == "agent" and pick["actor_key"] == "dev-2"
    assert (pick["from_state"], pick["to_state"]) == ("beauftragt", "in_arbeit")


# --- pick / update / done / release ---------------------------------------------------------

def test_pick_setzt_in_arbeit_und_ack():
    c = _new(who=DEV2.who())
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick", "eta": "15:30"}, DEV2)
    assert card["state"] == "in_arbeit" and card["eta"] == "15:30"
    assert card["picked"]["by_key"] == "dev-2" and card["picked"]["ack_via"] == "cli"


def test_pick_fremder_aktiver_pick_409_verwaist_erlaubt():
    c = _new()
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    assert _code(e) == (409, "already_picked") and e.value.detail == "dev-2"
    ks.transition(ACC, c["nr"], {"type": "mark", "mark": "verwaist"}, SYS)
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    assert card["picked"]["by_key"] == "dev-3" and "verwaist" not in card["marks"]
    assert card["assignee"]["key"] == "dev-3"


def test_pick_fremd_zugewiesen_403():
    c = _new(who=DEV2.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    assert _code(e) == (403, "not_yours")


def test_helfer_nur_zugewiesene():
    c = _new(who=DEV2.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, HELP)
    assert _code(e) == (403, "helper_scope")
    h = _new("Strategie: Preisstufen vergleichen und berichten.", who=HELP.who())
    card, _ = ks.transition(ACC, h["nr"], {"type": "pick"}, HELP)
    assert card["state"] == "in_arbeit"


def test_update_nur_pickender_und_version():
    c = _new(who=DEV2.who())
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "update", "note": "x"}, DEV3)
    assert _code(e) == (403, "not_yours")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "update", "note": "x", "version": card["version"] - 1}, DEV2)
    assert _code(e) == (409, "version_conflict") and e.value.card["nr"] == c["nr"]
    card, _ = ks.transition(ACC, c["nr"], {"type": "update", "note": "Hälfte fertig.", "eta": "16:00",
                                           "version": card["version"]}, DEV2)
    assert card["last"]["text"] == "Hälfte fertig." and card["eta"] == "16:00"
    assert card["state"] == "in_arbeit"


def test_done_ohne_proof_400_mit_proof_beendet_und_abschlusskarte():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "done"}, DEV2)
    assert _code(e) == (400, "bad_request") and e.value.detail == "proof required"
    card, evs = ks.transition(ACC, c["nr"], {"type": "done", "proof": "pr:612"}, DEV2)
    assert card["state"] == "beendet" and card["proof"]["kind"] == "pr" and card["proof"]["value"] == "612"
    assert any(e.get("done_card_wanted") for e in evs)


def test_done_mit_point_erst_alle_punkte_beendet():
    c = _new(who=DEV2.who(), points=["Abstand oben.", "Abstand unten."])
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    card, _ = ks.transition(ACC, c["nr"], {"type": "done", "proof": "erledigt", "point": 0}, DEV2)
    assert card["state"] == "in_arbeit" and card["points"][0]["done"] and card["points"][0]["proof"]
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "done", "proof": "x", "point": 7}, DEV2)
    assert _code(e) == (422, "invalid_value")
    card, _ = ks.transition(ACC, c["nr"], {"type": "done", "proof": "url:https://x.example/a", "point": 1}, DEV2)
    assert card["state"] == "beendet"


def test_done_ohne_point_beendet_sofort_offene_punkte_bleiben():
    c = _new(who=DEV2.who(), points=["A erledigen bitte.", "B erledigen bitte."])
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    card, _ = ks.transition(ACC, c["nr"], {"type": "done", "proof": "fertig"}, DEV2)
    assert card["state"] == "beendet" and not any(p["done"] for p in card["points"])


def test_proof_formen():
    assert ks.parse_proof("live:https://voicehook.ai/x")["kind"] == "live"
    assert ks.parse_proof("pr:12")["kind"] == "pr"
    assert ks.parse_proof("frei Text")["kind"] == "text"
    for bad in ("live:", "live:ftp://x", "url:keineurl", "pr:abc"):
        with pytest.raises(ks.KanbanError) as e:
            ks.parse_proof(bad)
        assert _code(e) == (422, "invalid_value")


def test_live_flag_ohne_url_422_nichts_geaendert():
    c = _new(who=DEV2.who())
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    with pytest.raises(ks.KanbanError):
        ks.transition(ACC, c["nr"], {"type": "done", "proof": "live:"}, DEV2)
    after = ks.get_card(ACC, c["nr"])
    assert after["state"] == "in_arbeit" and after["version"] == card["version"]


def test_live_textpraefix_ohne_link_ohne_link_markierung():
    p, marks = ks.proof_from_done_text("LIVE Preisseite neu.")
    assert p["kind"] == "text" and marks == ["ohne_link"]
    p, marks = ks.proof_from_done_text("LIVE Preisseite neu https://voicehook.ai/preise")
    assert p["kind"] == "live" and p["value"] == "https://voicehook.ai/preise" and marks == []


def test_release_nur_pickender_zurueck_beauftragt_wartet_bleibt():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "release"}, DEV3)
    assert _code(e) == (403, "not_yours")
    card, _ = ks.transition(ACC, c["nr"], {"type": "release"}, DEV2)
    assert card["state"] == "beauftragt" and card["picked"] is None and card["assignee"]["key"] == "dev-2"
    assert ks.events(ACC, c["nr"])[-1]["action"] == "released"
    # aus wartet bleibt wartet
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    _decide(c["nr"], "d-r1")
    card, _ = ks.transition(ACC, c["nr"], {"type": "release"}, DEV2)
    assert card["state"] == "wartet"


# --- Wiederöffnen ---------------------------------------------------------------------------

def _finish(nr, who=DEV2):
    ks.transition(ACC, nr, {"type": "pick"}, who)
    return ks.transition(ACC, nr, {"type": "done", "proof": "fertig"}, who)[0]


def test_wiederoeffnen_agent_nur_eigene():
    c = _new(who=DEV2.who())
    _finish(c["nr"])
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    assert _code(e) == (403, "not_yours")
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    assert card["state"] == "in_arbeit" and card["proof"] is None
    assert "reopened" in [e["action"] for e in ks.events(ACC, c["nr"])]


def test_closed_nur_owner_oeffnet():
    c = _new(who=DEV2.who())
    _finish(c["nr"])
    card, evs = ks.transition(ACC, c["nr"], {"type": "close", "decision_id": "dn1", "number": 40,
                                             "origin": ks.origin("owner", "click", "Inhaber"),
                                             "reply": "passt"}, OWNER)
    assert card["closed"]["decision_id"] == "dn1" and card["closed"]["reply"] == "passt"
    assert any(e.get("task_event") == "closed" for e in evs)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    assert _code(e) == (409, "card_closed")
    card, evs = ks.transition(ACC, c["nr"], {"type": "reopen"}, OWNER)
    assert card["closed"] is None and card["state"] in ("beauftragt", "in_arbeit")
    assert any(e.get("task_event") == "reopened" for e in evs)


def test_abhaken_nicht_beendeter_karte_setzt_owner_beleg():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    card, _ = ks.transition(ACC, c["nr"], {"type": "close", "decision_id": "dn2", "number": 41,
                                           "origin": ks.origin("owner", "voice", "Inhaber")}, OWNER)
    assert card["state"] == "beendet" and card["proof"]["kind"] == "owner"


# --- Owner gewinnt, Vorwärtsregel nur für den Spiegel -------------------------------------

def test_owner_move_alles_erlaubt_beendet_owner_beleg_ohne_abschlusskarte():
    c = _new(who=DEV2.who())
    card, evs = ks.transition(ACC, c["nr"], {"type": "move", "state": "beendet"}, OWNER)
    assert card["state"] == "beendet" and card["proof"] == {**card["proof"], "kind": "owner",
                                                            "value": "vom Inhaber abgeschlossen"}
    assert not any(e.get("done_card_wanted") for e in evs)
    card, _ = ks.transition(ACC, c["nr"], {"type": "move", "state": "beauftragt"}, OWNER)
    assert card["state"] == "beauftragt"


def test_move_nur_owner():
    c = _new(who=DEV2.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "move", "state": "beendet"}, DEV2)
    assert _code(e) == (403, "owner_only")


def test_wartet_ohne_entscheidung_invalid_transition():
    c = _new()
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "move", "state": "wartet"}, OWNER)
    assert _code(e) == (409, "invalid_transition")


def test_spiegel_nur_vorwaerts():
    c = _new(who=DEV2.who())
    _finish(c["nr"])
    card, evs = ks.transition(ACC, c["nr"], {"type": "mirror", "state": "in_arbeit", "text": "alt"}, DEV2)
    assert card["state"] == "beendet" and evs == []
    d = _new("Andere Aufgabe für den Spiegel testen hier.", who=DEV2.who())
    card, _ = ks.transition(ACC, d["nr"], {"type": "mirror", "state": "in_arbeit", "text": "läuft"}, DEV2)
    assert card["state"] == "in_arbeit" and card["picked"]["ack_via"] == "board"


def test_owner_gewinnt_gegen_alten_spiegel():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "move", "state": "beauftragt"}, OWNER, now=200.0)
    card, evs = ks.transition(ACC, c["nr"], {"type": "mirror", "state": "in_arbeit", "text": "x",
                                             "changed_at": 150.0}, DEV2, now=210.0)
    assert card["state"] == "beauftragt" and evs == []
    card, _ = ks.transition(ACC, c["nr"], {"type": "mirror", "state": "in_arbeit", "text": "x",
                                           "changed_at": 205.0}, DEV2, now=210.0)
    assert card["state"] == "in_arbeit"
    # ausdrückliche Agenten-Befehle gelten weiter
    e = _new("Dritte Karte für Owner-Vorrang prüfen.", who=DEV2.who())
    ks.transition(ACC, e["nr"], {"type": "move", "state": "beauftragt"}, OWNER, now=300.0)
    card, _ = ks.transition(ACC, e["nr"], {"type": "pick"}, DEV2, now=301.0)
    assert card["state"] == "in_arbeit"


def test_assign_owner_neu_zuweisen():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    ks.transition(ACC, c["nr"], {"type": "mark", "mark": "verwaist"}, SYS)
    card, evs = ks.transition(ACC, c["nr"], {"type": "assign", "assignee": DEV3.who()}, OWNER)
    assert card["state"] == "beauftragt" and card["picked"] is None
    assert card["assignee"]["key"] == "dev-3" and "verwaist" not in card["marks"]
    assert any(e.get("task_event") == "reassigned" for e in evs)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "assign", "assignee": DEV2.who()}, DEV2)
    assert _code(e) == (403, "owner_only")


def test_discard_markierung_zustand_bleibt():
    c = _new(who=DEV2.who())
    card, evs = ks.transition(ACC, c["nr"], {"type": "discard"}, OWNER)
    assert "verworfen" in card["marks"] and card["state"] == "beauftragt"
    assert any(e.get("task_event") == "discarded" for e in evs)


# --- Entscheidungen -------------------------------------------------------------------------

def _decide(nr, did, number=50, verdict=None, kind="decision", sender_agent="dev-2"):
    item = {"id": did, "number": number, "op": "op-dev2", "agent": sender_agent,
            "question": "Soll die Testnummer das Handy sein?", "options": ["Handy", "Festnetz"],
            "created": 10.0, "state": "open", "card": nr, "card_type": kind}
    _ond(ACC, "room-1", item, "created")
    return item


def test_alle_entscheidungen_im_konto_auch_ohne_karte():
    item = {"id": "d-free", "number": 7, "op": "op", "agent": "dev-9", "question": "Blau oder Grün für den Knopf?",
            "options": ["Blau", "Grün"], "created": 1.0, "state": "open"}
    _ond(ACC, "room-1", item, "created")
    assert ks.get_decision(ACC, "d-free")["state"] == "open"
    assert ks.list_cards(ACC, OWNER, "all") == []   # offen: keine Karte (Abschnitt 23)


def test_entscheidung_link_wartet_und_antwort_weiter():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    item = _decide(c["nr"], "d1")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "wartet" and card["open_decisions"] == 1
    assert card["decisions"][0]["number"] == 50
    _decide(c["nr"], "d2", number=51)
    item.update(state="decided", verdict="option", option=0, via="click", by="Inhaber",
                answered_by="owner", answered_via="click", answered_by_label="", decided_at=20.0)
    evs = _ond(ACC, "room-1", item, "decided")
    assert ks.get_card(ACC, c["nr"])["state"] == "wartet"   # d2 noch offen
    assert any(e.get("task_event") == "decision_answered" for e in evs)
    d2 = ks.get_decision(ACC, "d2")
    d2.update(id="d2", state="decided", verdict="yes")
    _ond(ACC, "room-1", d2, "decided")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "in_arbeit" and card["open_decisions"] == 0
    assert ks.get_decision(ACC, "d1")["answered_by"] == "owner"


def test_herkunft_abgeleitet_aus_via_wenn_origin_fehlt():
    c = _new(who=DEV2.who())
    item = _decide(c["nr"], "d-v")
    item.update(state="decided", verdict="yes", via="voice", by="Inhaber")
    _ond(ACC, "room-1", item, "decided")
    d = ks.get_decision(ACC, "d-v")
    assert (d["answered_by"], d["answered_via"]) == ("delta_voice", "voice")


def test_entscheidung_ohne_karte_erzeugt_karte_aus_entscheidung_einmal():
    item = {"id": "d-x", "number": 9, "op": "op", "agent": "dev-2",
            "question": "Preisseite: Preisstufen zuerst monatlich zeigen?", "options": ["Monatlich", "Jährlich"],
            "created": 1.0, "state": "open"}
    _ond(ACC, "room-1", item, "created")
    item.update(state="decided", verdict="option", option=0, via="click", by="Inhaber")
    _ond(ACC, "room-1", item, "decided")
    _ond(ACC, "room-1", item, "decided")
    cards = ks.list_cards(ACC, OWNER, "all")
    assert len(cards) == 1
    c = cards[0]
    assert c["state"] == "beendet" and "aus_entscheidung" in c["marks"]
    assert c["proof"]["kind"] == "decision" and "Monatlich" in c["title"]


def test_widerruf_zurueck_nach_wartet_auch_wenn_weiter():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    item = _decide(c["nr"], "d-u")
    item.update(state="decided", verdict="yes", via="voice")
    _ond(ACC, "room-1", item, "decided")
    ks.transition(ACC, c["nr"], {"type": "done", "proof": "fertig"}, DEV2)
    item.update(state="revoked")
    evs = _ond(ACC, "room-1", item, "revoked")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "wartet" and card["open_decisions"] == 1
    assert any(e.get("task_event") == "decision_revoked" for e in evs)


def test_widerruf_closed_karte_zustand_bleibt():
    c = _new(who=DEV2.who())
    item = _decide(c["nr"], "d-c")
    item.update(state="decided", verdict="yes", via="click")
    _ond(ACC, "room-1", item, "decided")
    _finish(c["nr"])
    ks.transition(ACC, c["nr"], {"type": "close", "decision_id": "dn", "number": 3,
                                 "origin": ks.origin("owner", "click", "")}, OWNER)
    _ond(ACC, "room-1", {**item, "state": "revoked"}, "revoked")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "beendet" and card["closed"] and card["open_decisions"] == 1


def test_verworfen_mit_offenen_entscheidungen():
    c = _new(who=DEV2.who())
    item = _decide(c["nr"], "d-w")
    ks.transition(ACC, c["nr"], {"type": "discard"}, OWNER)
    card = ks.get_card(ACC, c["nr"])
    assert card["open_decisions"] == 1 and "verworfen" in card["marks"]
    assert ks.wartet_violations(ACC) == []          # ausgenommen
    item.update(state="decided", verdict="yes", via="click")
    _ond(ACC, "room-1", item, "decided")
    assert ks.get_card(ACC, c["nr"])["state"] == "wartet"   # Antwort ändert den Zustand nicht


def test_invariante_wartet_braucht_offene_entscheidung():
    c = _new(who=DEV2.who())
    item = _decide(c["nr"], "d-i")
    assert ks.wartet_violations(ACC) == []          # Positivkontrolle
    _ond(ACC, "room-1", {**item, "state": "void"}, "void")
    v = ks.wartet_violations(ACC)
    assert [x["nr"] for x in v] == [c["nr"]] and v[0]["decision"]["decision_id"] == "d-i"


def test_abschlusskarte_link_und_abhaken_schliesst():
    c = _new(who=DEV2.who())
    _finish(c["nr"])
    done = {"id": "dd1", "number": 60, "op": "op", "agent": "dev-2", "question": "Erledigt: Abstand.",
            "options": ["Gesehen"], "created": 5.0, "state": "unseen", "card_type": "done", "card": c["nr"]}
    _ond(ACC, "room-1", done, "created")
    card = ks.get_card(ACC, c["nr"])
    assert card["done_card"] == {"decision_id": "dd1", "number": 60, "state": "unseen"}
    assert card["open_decisions"] == 0
    done.update(state="decided", verdict="seen", via="click", answered_by="owner",
                answered_via="click", answered_by_label="", text="Danke")
    _ond(ACC, "room-1", done, "decided")
    card = ks.get_card(ACC, c["nr"])
    assert card["closed"]["decision_id"] == "dd1" and card["closed"]["reply"] == "Danke"
    assert card["done_card"]["state"] == "seen"


# --- Zuordnung done/LIVE --------------------------------------------------------------------

def test_zuordnung_reihenfolge():
    a = _new("Handymenü: Abstand unter dem letzten Punkt angleichen.", who=DEV2.who())
    b = _new("Preisseite: neue Preisstufen live schalten.", who=DEV2.who())
    assert ks.match_card(ACC, "dev-2", "irgendwas", card=b["nr"]) == b["nr"]       # 1 explizit
    assert ks.match_card(ACC, "dev-2", "Karte 1 ist durch") == a["nr"]            # 2 Nummer im Text
    assert ks.match_card(ACC, "dev-2", "PR #1 gemergt") is None                    # #n zählt nicht
    assert ks.match_card(ACC, "dev-2", "Handymenü: Abstand unter dem letzten Punkt angeglichen.") == a["nr"]  # 3
    assert ks.match_card(ACC, "dev-3", "Handymenü: Abstand unter dem letzten Punkt angeglichen.") is None
    ks.transition(ACC, b["nr"], {"type": "pick"}, DEV2)
    assert ks.match_card(ACC, "dev-2", "fertig gemacht") == b["nr"]               # 4 genau eine in_arbeit
    ks.transition(ACC, a["nr"], {"type": "pick"}, DEV2)
    assert ks.match_card(ACC, "dev-2", "fertig gemacht") is None                  # zwei -> keine


# --- Spiegel (Statusboard) ------------------------------------------------------------------

def test_spiegel_open_doing_done_und_idempotent():
    r = ks.mirror(ACC, DEV2, "open", "Handymenü: Abstand unter dem letzten Punkt angleichen.")
    assert r["result"] == "created"
    again = ks.mirror(ACC, DEV2, "open", "Handymenü: Abstand unter dem letzten Punkt angleichen.")
    assert again == {"result": "same", "nr": r["nr"]}
    ks.mirror(ACC, DEV2, "doing", "Handymenü: Abstand unter dem letzten Punkt angleichen.")
    assert ks.get_card(ACC, r["nr"])["state"] == "in_arbeit"
    d = ks.mirror(ACC, DEV2, "done", "LIVE Handymenü: Abstand unter dem letzten Punkt angeglichen.")
    card = ks.get_card(ACC, r["nr"])
    assert d["nr"] == r["nr"] and card["state"] == "beendet" and "ohne_link" in card["marks"]
    assert d.get("done_card_wanted") is True


def test_spiegel_altes_open_auf_beendet_oeffnet_nicht():
    r = ks.mirror(ACC, DEV2, "open", "Theme-Schalter im Kopfbereich umbauen.", changed_at=1.0, now=1.0)
    ks.mirror(ACC, DEV2, "done", "Theme-Schalter im Kopfbereich umbauen.", proof="pr:5", now=2.0)
    r2 = ks.mirror(ACC, DEV2, "open", "Theme-Schalter im Kopfbereich umbauen.", changed_at=1.0, now=3.0)
    assert r2["result"] == "same" and ks.get_card(ACC, r["nr"])["state"] == "beendet"
    r3 = ks.mirror(ACC, DEV2, "open", "Theme-Schalter im Kopfbereich umbauen.", changed_at=4.0, now=4.0)
    assert r3["result"] == "created" and r3["nr"] != r["nr"]   # Board-Weg: neue Karte mit follows
    assert any("follows" in (e["note"] or "") for e in ks.events(ACC, r3["nr"]))


def test_dublette_zweier_sessions_frage_nie_still():
    a = ks.mirror(ACC, DEV2, "open", "Preisseite: neue Preisstufen live schalten.")
    b = ks.mirror(ACC, DEV3, "open", "Preisseite: neue Preisstufen live schalten.")
    assert b["result"] == "ask_duplicate" and b["nr"] != a["nr"] and b["pending_id"]
    ks.link_pending(ACC, b["pending_id"], "dup-1", number=11)
    assert len(ks.list_cards(ACC, OWNER, "all")) == 2       # nichts zusammengeführt
    p = ks.pending(ACC)
    assert p[0]["kind"] == "ask_duplicate" and p[0]["resolved_at"] is None
    res = ks.resolve_pending(ACC, "dup-1", "option", 0, CLICK)
    assert res["result"] == "merged"
    assert "verworfen" in ks.get_card(ACC, b["nr"])["marks"]
    assert "verworfen" not in ks.get_card(ACC, a["nr"])["marks"]


def test_dublette_beide_behalten_nie_wieder_fragen():
    ks.mirror(ACC, DEV2, "open", "Rückruf: Testnummer im Konto hinterlegen.")
    b = ks.mirror(ACC, DEV3, "open", "Rückruf: Testnummer im Konto hinterlegen.")
    ks.link_pending(ACC, b["pending_id"], "dup-2", number=12)
    ks.resolve_pending(ACC, "dup-2", "option", 2, CLICK)
    again = ks.mirror(ACC, DEV3, "open", "Rückruf: Testnummer im Konto hinterlegen.")
    assert again["result"] == "same"
    assert len(ks.pending(ACC, open_only=True)) == 0


# --- propose (Delta) ------------------------------------------------------------------------

def _prop(title, assignee=None, **kw):
    p = {"title": title, "answered_by": "delta_voice",
         "answered_via": "voice", "room": "room-1", "at": 100.0, "wording": "Pass auf, " + title}
    if assignee:
        p["assignee"] = assignee
    p.update(kw)
    return p


def test_propose_created_nummer_vom_store_und_satz():
    _seen(ACC, "dev-2", "dev-2", "agent", "room-1", at=99.0)
    r = ks.propose(ACC, "room-1", _prop("voicehook CLI: dev-2 baut task pick und task done.", "dev-2"))
    assert r["result"] == "created" and r["nr"] == 1
    assert r["sentence"] == "Ich lege das als Aufgabe für dev-2 an, Karte 1."
    card = ks.get_card(ACC, 1)
    assert card["assignee"]["key"] == "dev-2" and card["source"]["wording"].startswith("Pass auf")
    assert ks.events(ACC, 1)[0]["actor_kind"] == "delta_voice"


def test_propose_rejected():
    assert ks.propose(ACC, "r", _prop("  "))["result"] == "rejected"
    r = ks.propose(ACC, "r", _prop("Etwas Neues bauen für die Seite."), gate={"owner": False})
    assert (r["result"], r["reason"]) == ("rejected", "not_owner")
    r = ks.propose(ACC, "r", _prop("Etwas Neues bauen für die Seite."), gate={"fresh": False})
    assert r["reason"] == "not_fresh"
    r = ks.propose(ACC, "r", _prop("Etwas Neues bauen für die Seite."), gate={"grounded": False})
    assert r["reason"] == "not_grounded"
    assert ks.list_cards(ACC, OWNER, "all") == []


def test_propose_duplicate_gleicher_zustaendiger_aendert_nichts():
    _seen(ACC, "dev-2", "dev-2", "agent", "room-1")
    a = ks.propose(ACC, "r", _prop("voicehook CLI: dev-2 baut task pick und task done.", "dev-2"))
    v = ks.get_card(ACC, a["nr"])["version"]
    b = ks.propose(ACC, "r", _prop("voicehook CLI: dev-2 baut task pick und task done.", "dev-2"))
    assert b["result"] == "duplicate" and b["nr"] == a["nr"]
    assert ks.get_card(ACC, a["nr"])["version"] == v


def test_propose_ask_duplicate_anderer_zustaendiger_pending_ohne_karte():
    _seen(ACC, "dev-2", "dev-2", "agent", "r")
    _seen(ACC, "dev-3", "dev-3", "agent", "r")
    ks.propose(ACC, "r", _prop("voicehook CLI: task pick und task done bauen.", "dev-2"))
    b = ks.propose(ACC, "r", _prop("voicehook CLI: task pick und task done bauen.", "dev-3"))
    assert b["result"] == "ask_duplicate" and "nr" not in b and b["pending_id"]
    assert len(ks.list_cards(ACC, OWNER, "all")) == 1
    assert ks.pending(ACC)[0]["kind"] == "ask_duplicate"


def test_propose_ask_merge_grauzone_und_aufloesen():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    sim = decisions.similarity("Preisseite: Preisstufen zuerst monatlich zeigen lassen.",
                               "Preisseite: Jahresrabatt groß neben den Preisstufen zeigen.")
    assert decisions.TOPIC_SIMILAR <= sim < decisions.SIMILAR    # Grauzone belegt
    assert b["result"] == "ask_merge" and "nr" not in b
    assert f"Karte {a['nr']}" in b["sentence"]
    ks.link_pending(ACC, b["pending_id"], "m1", number=52)
    r = ks.resolve_pending(ACC, "m1", "option", 1, CLICK)
    assert r["result"] == "point_added" and r["nr"] == a["nr"]
    assert ks.get_card(ACC, a["nr"])["points"][0]["text"].startswith("Preisseite: Jahresrabatt")
    assert ks.pending(ACC, open_only=True) == []


def test_propose_ask_merge_option_a_legt_neu_an():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    ks.link_pending(ACC, b["pending_id"], "m2", number=53)
    r = ks.resolve_pending(ACC, "m2", "option", 0, CLICK)
    assert r["result"] == "created" and r["nr"] != a["nr"]
    assert ks.get_card(ACC, r["nr"])["title"].startswith("Preisseite: Jahresrabatt")
    assert ks.get_card(ACC, a["nr"])["points"] == []


def test_propose_unter_topic_similar_neu():
    ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Rückruf: Testnummer im Konto hinterlegen und prüfen."))
    assert b["result"] == "created"


def test_propose_same_as_ohne_code_schwelle_ignoriert():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Rückruf: Testnummer im Konto hinterlegen und prüfen.", same_as=a["nr"]))
    assert b["result"] == "created" and b["nr"] != a["nr"]


def test_propose_treffer_auf_beendet_ask_reopen_nie_still():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    ks.transition(ACC, a["nr"], {"type": "move", "state": "beendet"}, OWNER)
    v = ks.get_card(ACC, a["nr"])["version"]
    b = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    assert b["result"] == "ask_reopen" and "nr" not in b
    assert ks.get_card(ACC, a["nr"])["version"] == v
    ks.link_pending(ACC, b["pending_id"], "ro", number=54)
    r = ks.resolve_pending(ACC, "ro", "option", 0, CLICK)
    assert r["result"] == "reopened" and ks.get_card(ACC, a["nr"])["state"] == "beauftragt"


def test_propose_closed_immer_neue_karte():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    ks.transition(ACC, a["nr"], {"type": "close", "decision_id": "dz", "number": 1,
                                 "origin": ks.origin("owner", "click", "")}, OWNER)
    b = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    assert b["result"] == "created" and b["nr"] != a["nr"]


def test_propose_ask_assignee_mehrdeutig_karte_wartet():
    _seen(ACC, "werkbank: dev-2", "werkbank: dev-2", "agent", "r")
    _seen(ACC, "laptop: dev-2", "laptop: dev-2", "agent", "r")
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", "dev-2"))
    assert r["result"] == "ask_assignee" and r["nr"] and r["pending_id"]
    assert ks.get_card(ACC, r["nr"])["state"] == "beauftragt"     # Invariante: erst mit Link wartet
    ks.link_pending(ACC, r["pending_id"], "as1", number=55)
    card = ks.get_card(ACC, r["nr"])
    assert card["state"] == "wartet" and card["assignee"] is None and card["open_decisions"] == 1
    res = ks.resolve_pending(ACC, "as1", "option", 1, CLICK)   # Kandidaten nach Label sortiert
    card = ks.get_card(ACC, r["nr"])
    assert res["result"] == "assigned" and card["assignee"]["key"] == "werkbank: dev-2"
    assert card["state"] == "beauftragt"


def test_propose_unbekannter_name_kein_zustaendiger():
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", "dev-7"))
    assert r["result"] == "created" and ks.get_card(ACC, r["nr"])["assignee"] is None


def test_propose_sensitiv_wartet_freigabe_nein_verworfen():
    r = ks.propose(ACC, "r", _prop("Alle Testkonten in der Datenbank löschen."), gate={"sensitive": True})
    assert r["result"] == "created" and r["ask"] and r["pending_id"]
    ks.link_pending(ACC, r["pending_id"], "fg1", number=56)
    card = ks.get_card(ACC, r["nr"])
    assert card["state"] == "wartet"
    d = ks.get_decision(ACC, "fg1")
    _ond(ACC, "r", {**d, "id": d["decision_id"], "state": "decided", "verdict": "no",
                              "via": "voice"}, "decided",
         origin=ks.origin("delta_voice", "voice"))
    assert "verworfen" in ks.get_card(ACC, r["nr"])["marks"]


def test_propose_ask_liefert_pending_id_und_frage_ohne_board():
    """10.4: Store legt nichts aufs Board; Aufrufer legt an, dann link_pending, dann Satz mit Nummer."""
    ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    assert b["result"] == "ask_merge" and b["pending_id"]
    assert set(b["ask"]) == {"question", "options", "context"} and len(b["ask"]["options"]) == 2
    assert ks.pending(ACC)[0]["decision_id"] in ("", None)
    linked = ks.link_pending(ACC, b["pending_id"], "live-1", number=52)
    assert "Nummer 52" in linked["sentence"]
    assert ks.pending(ACC)[0]["decision_id"] == "live-1"
    assert ks.get_decision(ACC, "live-1")["asked_by"] == "Kanban"
    with pytest.raises(ks.KanbanError) as e:
        ks.link_pending(ACC, "gibtsnicht", "live-2", number=53)
    assert _code(e)[0] == 404


def test_resolve_pending_mit_herkunft_und_einmalig():
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    ks.link_pending(ACC, b["pending_id"], "live-9", number=9)
    org = ks.origin("delta_voice", "voice", "")
    r = ks.resolve_pending(ACC, "live-9", "option", 1, org)
    assert r["result"] == "point_added" and r["nr"] == a["nr"]
    assert ks.events(ACC, a["nr"])[-1]["actor_kind"] == "delta_voice"
    again = ks.resolve_pending(ACC, "live-9", "option", 0, org)
    assert again["result"] == "already_resolved"
    assert len(ks.get_card(ACC, a["nr"])["points"]) == 1


def test_kanban_frage_im_hub_created_verlinkt_nicht_per_aehnlichkeit():
    c = _new("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen.", who=DEV2.who())
    _ond(ACC, "r", {"id": "kq", "number": 5, "op": "op-hub", "agent": "Kanban", "question":
                              "Preisseite: Jahresrabatt groß neben den Preisstufen zeigen?",
                              "options": ["A", "B"], "state": "open"}, "created", who_key="dev-2", kanban_ask=True)
    assert ks.get_card(ACC, c["nr"])["state"] == "beauftragt"


# --- Owner-Befehle (10.2) -------------------------------------------------------------------

def test_owner_befehle_nur_owner():
    c = _new(who=DEV2.who())
    r = ks.task_move(ACC, "r", {"nr": c["nr"], "state": "beendet", "actor_kind": "agent"})
    assert (r["result"], r["reason"]) == ("rejected", "not_owner") and r["sentence"]
    assert ks.get_card(ACC, c["nr"])["state"] == "beauftragt"
    ok = ks.task_move(ACC, "r", {"nr": c["nr"], "state": "beendet", "actor_kind": "owner"})
    assert ok["result"] == "ok" and ok["nr"] == c["nr"] and ok["sentence"]
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "beendet" and card["proof"]["kind"] == "owner"


def test_owner_befehle_fehlergruende():
    r = ks.task_move(ACC, "r", {"nr": 99, "state": "beendet", "actor_kind": "owner"})
    assert r["reason"] == "unknown_card"
    c = _new(who=DEV2.who())
    r = ks.task_move(ACC, "r", {"nr": c["nr"], "state": "wartet", "actor_kind": "owner"})
    assert r["reason"] == "invalid_transition"


def test_task_reopen_auch_closed_und_discard():
    c = _new(who=DEV2.who())
    _finish(c["nr"])
    ks.transition(ACC, c["nr"], {"type": "close", "decision_id": "dn", "number": 3,
                                 "origin": ks.origin("owner", "click", "")}, OWNER)
    r = ks.task_reopen(ACC, "r", {"nr": c["nr"], "actor_kind": "owner"})
    assert r["result"] == "ok" and ks.get_card(ACC, c["nr"])["closed"] is None
    r = ks.task_discard(ACC, "r", {"nr": c["nr"], "actor_kind": "owner"})
    assert r["result"] == "ok" and "verworfen" in ks.get_card(ACC, c["nr"])["marks"]


def test_task_assign_name_eindeutig_und_mehrdeutig():
    _seen(ACC, "dev-3", "dev-3", "agent", "r")
    _seen(ACC, "werkbank: dev-2", "werkbank: dev-2", "agent", "r")
    _seen(ACC, "laptop: dev-2", "laptop: dev-2", "agent", "r")
    c = _new()
    r = ks.task_assign(ACC, "r", {"nr": c["nr"], "assignee": "dev-3", "actor_kind": "owner"})
    assert r["result"] == "ok" and ks.get_card(ACC, c["nr"])["assignee"]["key"] == "dev-3"
    r = ks.task_assign(ACC, "r", {"nr": c["nr"], "assignee": "dev-2", "actor_kind": "owner"})
    assert r["result"] == "ask_assignee" and r["pending_id"] and len(r["ask"]["options"]) == 2
    ks.link_pending(ACC, r["pending_id"], "qa", number=7)
    res = ks.resolve_pending(ACC, "qa", "option", 0, ks.origin("owner", "click", ""))
    assert res["result"] == "assigned"
    assert ks.get_card(ACC, c["nr"])["assignee"]["key"] == "laptop: dev-2"
    r = ks.task_assign(ACC, "r", {"nr": c["nr"], "assignee": "dev-9", "actor_kind": "owner"})
    assert (r["result"], r["reason"]) == ("rejected", "ambiguous")


def test_task_correct_innerhalb_undo_s_und_zu_spaet():
    _seen(ACC, "dev-3", "dev-3", "agent", "r")
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen."), now=1000.0)
    ok = ks.task_correct(ACC, "r", {"nr": r["nr"], "assignee": "dev-3", "actor_kind": "owner"}, now=1100.0)
    assert ok["result"] == "ok" and ks.get_card(ACC, r["nr"])["assignee"]["key"] == "dev-3"
    late = ks.task_correct(ACC, "r", {"nr": r["nr"], "title": "Neu gesagt.", "actor_kind": "owner"},
                           now=1000.0 + decisions.UNDO_S + 1)
    assert (late["result"], late["reason"]) == ("rejected", "too_late")


# --- Ansagen und Live-Ereignisse (10.3) -----------------------------------------------------

def test_unannounced_und_mark_announced():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick", "eta": "15:30"}, DEV2, room="room-1")
    todo = ks.unannounced(ACC)
    assert all("events" not in x and "event_id" in x for x in todo)       # Ereignisse, keine Karten
    picked = [x for x in todo if x["action"] == "picked"]
    assert len(picked) == 1
    ev = picked[0]
    assert {"event_id", "nr", "from_state", "to_state", "actor_kind", "actor_label", "at", "note",
            "eta", "decision_number", "card"} <= set(ev)
    assert "id" not in ev
    assert (ev["nr"], ev["from_state"], ev["to_state"], ev["actor_kind"]) == (c["nr"], "beauftragt",
                                                                              "in_arbeit", "agent")
    assert ev["eta"] == "15:30" and ev["decision_number"] is None
    assert ev["card"] == {"nr": c["nr"], "title": c["title"], "state": "in_arbeit",
                          "assignee": DEV2.who()}
    ids = [x["event_id"] for x in todo]
    assert [x["event_id"] for x in ks.unannounced(ACC, room="room-1")] == [ev["event_id"]]
    assert ks.unannounced(ACC, room="anderer") == []
    assert ks.mark_announced(ACC, event_ids=ids, at=5.0, by="delta") == len(ids)
    assert ks.unannounced(ACC) == []
    assert ks.mark_announced(ACC, ids, at=6.0, by="delta") == 0    # höchstens einmal


def test_fertig_ereignis_traegt_beleg():
    got = []
    ks.subscribe(ACC, got.append)
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    ks.transition(ACC, c["nr"], {"type": "done", "proof": "pr:123"}, DEV2)
    want = {"kind": "pr", "value": "123"}
    fertig = [x for x in ks.unannounced(ACC) if x["to_state"] == "beendet"]
    assert fertig and all(x["proof"] == want for x in fertig)
    live = [x for x in got if x["to_state"] == "beendet" and x["from_state"] != "beendet"]
    assert live and all(x["proof"] == want for x in live)
    andere = [x for x in ks.unannounced(ACC) if x["to_state"] != "beendet"]
    assert andere and all(x["proof"] is None for x in andere)
    assert all(x["proof"] is None for x in got if x["to_state"] != "beendet")


def test_unannounced_wartet_traegt_decision_number():
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    _decide(c["nr"], "d-num", number=43)
    w = [x for x in ks.unannounced(ACC) if x["to_state"] == "wartet" and x["from_state"] != "wartet"]
    assert len(w) == 1 and w[0]["decision_number"] == 43
    assert all(x["decision_number"] is None for x in ks.unannounced(ACC) if x["to_state"] != "wartet")


def test_delta_saetze_gelten_als_angesagt():
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen."))
    ks.task_discard(ACC, "r", {"nr": r["nr"], "actor_kind": "owner"})
    assert ks.unannounced(ACC) == []


def test_subscribe_idempotent_fehler_bricht_nie_ab():
    got, boom = [], []

    def fn(ev):
        got.append(ev)

    def bad(ev):
        boom.append(1)
        raise RuntimeError("kaputt")

    un = ks.subscribe(ACC, fn)
    ks.subscribe(ACC, fn)                       # idempotent je (account, fn)
    ks.subscribe(ACC, bad)
    ks.subscribe("acc-2", fn)
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    assert [e["action"] for e in got] == ["created", "picked"] and boom == [1, 1]
    assert got[-1]["nr"] == c["nr"] and got[-1]["account"] == ACC and got[-1]["id"]
    un()
    ks.transition(ACC, c["nr"], {"type": "update", "note": "weiter"}, DEV2)
    assert len(got) == 2
    un()                                        # zweimal abmelden schadet nicht
    late = []
    ks.subscribe(ACC, late.append)
    with pytest.raises(ks.KanbanError):        # Rollback: kein Ereignis
        ks.transition(ACC, c["nr"], {"type": "done"}, DEV2)
    assert late == []
    ks.transition(ACC, c["nr"], {"type": "update", "note": "Positivkontrolle"}, DEV2)
    assert [e["action"] for e in late] == ["updated"]


def test_granularitaet_topic_haengt_punkt_an_order_nicht():
    assert ks.granularity(ACC) == "order"
    ks.set_granularity(ACC, "topic")
    a = ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    assert b["result"] == "point_added" and b["nr"] == a["nr"]
    ks.set_granularity(ACC, "order")      # Umschalten ohne Migration, Karte bleibt
    assert len(ks.get_card(ACC, a["nr"])["points"]) == 1
    with pytest.raises(ks.KanbanError):
        ks.set_granularity(ACC, "egal")


def test_correct_nur_innerhalb_undo_s():
    _seen(ACC, "dev-3", "dev-3", "agent", "r")
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen."), now=1000.0)
    card, _ = ks.transition(ACC, r["nr"], {"type": "correct", "assignee": DEV3.who()}, OWNER, now=1100.0)
    assert card["assignee"]["key"] == "dev-3"
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, r["nr"], {"type": "correct", "title": "Neu."}, OWNER,
                      now=1000.0 + decisions.UNDO_S + 1)
    assert _code(e) == (409, "invalid_transition") and e.value.detail == "too_late"


def test_correct_assignee_setzt_ask_assignee_void():
    _seen(ACC, "werkbank: dev-2", "werkbank: dev-2", "agent", "r")
    _seen(ACC, "laptop: dev-2", "laptop: dev-2", "agent", "r")
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", "dev-2"), now=10.0)
    ks.link_pending(ACC, r["pending_id"], "as2", number=57, now=11.0)
    card, evs = ks.transition(ACC, r["nr"], {"type": "correct", "assignee": DEV3.who()}, OWNER, now=20.0)
    assert ks.get_decision(ACC, "as2")["state"] == "void"
    assert any(e.get("void_decision") == "as2" for e in evs)
    assert card["state"] == "beauftragt"


# --- Verwaist --------------------------------------------------------------------------------

def test_orphan_s_ist_vorhandene_konstante():
    assert ks.orphan_s() == decisions.orphan_close_s() == decisions.ORPHAN_S == boardcache.GONE_KEEP_S


def test_stale_s_zwei_tage_und_env(monkeypatch):
    assert ks.stale_s() == ks.STALE_S == 48 * 3600.0
    monkeypatch.setenv("VOICEHOOK_KANBAN_STALE_S", "120")
    assert ks.stale_s() == 120.0
    for bad in ("0", "-5", "abc"):
        monkeypatch.setenv("VOICEHOOK_KANBAN_STALE_S", bad)
        assert ks.stale_s() == ks.STALE_S


def test_verwaist_nach_stale_s_und_zurueck():
    _seen(ACC, "dev-2", "dev-2", "agent", "r", at=1000.0)
    c = _new(who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2, now=1000.0)
    # nach ORPHAN_S (30 Min) noch nicht: die Konto-Frist ist stale_s()
    assert ks.orphan_check(ACC, now=1000.0 + ks.orphan_s() + 1) == []
    assert ks.orphan_check(ACC, now=1000.0 + ks.stale_s() - 1) == []        # Positivkontrolle
    out = ks.orphan_check(ACC, now=1000.0 + ks.stale_s() + 1)
    assert out == [{"nr": c["nr"], "event": "orphaned"}]
    card = ks.get_card(ACC, c["nr"])
    assert "verwaist" in card["marks"] and card["state"] == "in_arbeit"
    _seen(ACC, "dev-2", "dev-2", "agent", "r", at=5000.0)
    assert "verwaist" not in ks.get_card(ACC, c["nr"])["marks"]
    assert ks.events(ACC, c["nr"])[-1]["action"] == "unmarked"


def test_verwaist_ausnahmen():
    _seen(ACC, "dev-2", "dev-2", "agent", "r", at=0.0)
    a = _new("Aufgabe ohne Zuständigen bleibt ruhig.")
    b = _new("Verworfene Aufgabe bleibt ruhig hier.", who=DEV2.who())
    ks.transition(ACC, b["nr"], {"type": "discard"}, OWNER)
    c = _new("Aktiver Nachfolger hält Karte frisch.", who=DEV2.who())
    out = ks.orphan_check(ACC, now=ks.stale_s() * 3, active=["dev-2"])
    assert out == []
    out = ks.orphan_check(ACC, now=ks.stale_s() * 3)
    assert [o["nr"] for o in out] == [c["nr"]]
    assert a["nr"] not in [o["nr"] for o in out]


# --- Listen und Löschen --------------------------------------------------------------------

def test_list_scopes():
    a = _new("Karte für dev-2 zugewiesen hier.", who=DEV2.who())
    b = _new("Karte ohne Zuständigen frei hier.")
    c = _new("Karte für den Helfer Strategie hier.", who=HELP.who())
    mine = [x["nr"] for x in ks.list_cards(ACC, DEV2, "mine")]
    assert mine == [a["nr"]]
    assert {x["nr"] for x in ks.list_cards(ACC, DEV2, "all")} == {a["nr"], b["nr"]}
    assert [x["nr"] for x in ks.list_cards(ACC, HELP, "all")] == [c["nr"]]
    assert len(ks.list_cards(ACC, OWNER, "all")) == 3


def test_loeschen_hart_und_konto():
    c = _new(source={"wording": "Inhabers Satz.", "at": 1.0})
    ks.delete_card(ACC, c["nr"])
    conn = sqlite3.connect(str(ks.db_path()))
    assert conn.execute("SELECT COUNT(*) FROM kanban_event").fetchone()[0] == 0
    _new("Noch eine Aufgabe zum Löschen.")
    ks.delete_account(ACC)
    assert conn.execute("SELECT COUNT(*) FROM kanban_card").fetchone()[0] == 0


# --- Runde 2: Spiegel nur auf eigene Karten (Gegenprüfung Punkt 1) ---------------------------

def test_spiegel_explizite_nummer_fremde_gepickte_karte_nie():
    c = _new("Preisseite: neue Preisstufen live schalten.", who=DEV3.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    v = ks.get_card(ACC, c["nr"])["version"]
    r = ks.mirror(ACC, DEV2, "done", f"Karte {c['nr']} ist fertig.")              # Regel 2
    assert r["result"] == "unassigned"
    r = ks.mirror(ACC, DEV2, "done", "erledigt", card=c["nr"])                      # Regel 1
    assert r["result"] == "unassigned"
    r = ks.mirror(ACC, DEV2, "doing", f"Karte {c['nr']} läuft bei mir.")
    assert r["result"] == "unassigned"
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "in_arbeit" and card["version"] == v and card["picked"]["by_key"] == "dev-3"
    assert len(ks.list_cards(ACC, OWNER, "all")) == 1                               # keine neue Karte
    assert ks.match_card(ACC, "dev-2", f"Karte {c['nr']} ist fertig.") is None
    # Positivkontrolle: der Pickende selbst
    r = ks.mirror(ACC, DEV3, "done", f"Karte {c['nr']} ist fertig.", proof="pr:7")
    assert r["result"] == "done" and ks.get_card(ACC, c["nr"])["state"] == "beendet"


def test_spiegel_fremd_zugewiesene_ungepickte_karte_nie_uebernommen():
    c = _new("Handymenü: Abstand unter dem letzten Punkt angleichen.", who=DEV3.who())
    r = ks.mirror(ACC, DEV2, "doing", f"Karte {c['nr']}: Handymenü-Abstand.")
    assert r["result"] == "unassigned"
    card = ks.get_card(ACC, c["nr"])
    assert card["picked"] is None and card["assignee"]["key"] == "dev-3" and card["state"] == "beauftragt"


def test_spiegel_mir_zugewiesen_ungepickt_pickt_wie_task_pick():
    c = _new("Handymenü: Abstand unter dem letzten Punkt angleichen.", who=DEV2.who())
    r = ks.mirror(ACC, DEV2, "done", f"Karte {c['nr']} angeglichen.", proof="pr:612")
    card = ks.get_card(ACC, c["nr"])
    assert r["result"] == "done" and card["state"] == "beendet"
    assert card["picked"]["by_key"] == "dev-2"
    assert "picked" in [e["action"] for e in ks.events(ACC, c["nr"])]


def test_spiegel_regel_3_und_4_nur_eigene():
    c = _new("Preisseite: neue Preisstufen live schalten.", who=DEV3.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    # dev-3 ist zuständig und hat gepickt: für dev-2 fremd (Picker = Zuständiger, Runde 3)
    assert ks.match_card(ACC, "dev-2", "Preisseite: neue Preisstufen live schalten.") is None
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, OWNER)                      # Owner pickt nie
    assert _code(e) == (403, "not_yours")
    d = _new("Rückruf: Testnummer im Konto hinterlegen.", who=DEV2.who())
    assert ks.match_card(ACC, "dev-2", "Rückruf: Testnummer im Konto hinterlegen.") == d["nr"]  # Positiv


def test_abschlusskarte_eines_agenten_nie_an_fremde_karte():
    c = _new(who=DEV3.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    done = {"id": "dd-f", "number": 61, "op": "op", "agent": "dev-2", "question": "Erledigt.",
            "options": ["Gesehen"], "created": 5.0, "state": "unseen", "card_type": "done", "card": c["nr"]}
    _ond(ACC, "room-1", done, "created")
    assert ks.get_card(ACC, c["nr"])["done_card"] is None
    dec = {"id": "d-f", "number": 62, "op": "op", "agent": "dev-2", "question": "Handy oder Festnetz?",
           "options": ["Handy", "Festnetz"], "created": 6.0, "state": "open", "card": c["nr"]}
    _ond(ACC, "room-1", dec, "created")
    assert ks.get_card(ACC, c["nr"])["state"] == "in_arbeit"                      # nicht nach wartet
    _ond(ACC, "room-1", {**dec, "id": "d-own", "agent": "dev-3"}, "created")     # Positivkontrolle
    assert ks.get_card(ACC, c["nr"])["state"] == "wartet"


# --- Runde 2: Rechte je Ereignis (Gegenprüfung Punkt 2) --------------------------------------

def test_rechte_mark_unmark():
    mine = _new("Eigene Karte für Markierungen hier.", who=DEV2.who())
    other = _new("Fremde Karte für Markierungen hier.", who=DEV3.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, other["nr"], {"type": "mark", "mark": "neu"}, DEV2)
    assert _code(e) == (403, "not_yours")
    for m in ("verwaist", "verworfen"):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, mine["nr"], {"type": "mark", "mark": m}, DEV2)
        assert _code(e) == (403, "owner_only")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, mine["nr"], {"type": "mark", "mark": "verworfen"}, SYS)
    assert _code(e) == (403, "owner_only")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, mine["nr"], {"type": "mark", "mark": "neu"}, GUEST)
    assert _code(e) == (403, "owner_only")
    # Positivkontrollen
    card, _ = ks.transition(ACC, mine["nr"], {"type": "mark", "mark": "neu"}, DEV2)
    assert "neu" in card["marks"]
    card, _ = ks.transition(ACC, mine["nr"], {"type": "unmark", "mark": "neu"}, DEV2)
    assert "neu" not in card["marks"]
    card, _ = ks.transition(ACC, other["nr"], {"type": "mark", "mark": "verwaist"}, SYS)
    assert "verwaist" in card["marks"]
    card, _ = ks.transition(ACC, other["nr"], {"type": "mark", "mark": "verworfen"}, OWNER)
    assert "verworfen" in card["marks"]


def _dec_row(did, number, agent="dev-9"):
    _ond(ACC, "room-1", {"id": did, "number": number, "op": "op", "agent": agent, "question": "Frei?",
                         "options": ["Ja", "Nein"], "created": 1.0, "state": "open"}, "created")


def test_rechte_link_decision():
    c = _new("Karte für Entscheidungs-Links hier.", who=DEV3.who())
    _dec_row("ld1", 70)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld1", "number": 70}, DEV2)
    assert _code(e) == (403, "not_yours")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld1", "number": 70}, GUEST)
    assert _code(e) == (403, "owner_only")
    assert ks.get_card(ACC, c["nr"])["open_decisions"] == 0
    with pytest.raises(ks.KanbanError) as e:                                     # Absender dev-9
        ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld1", "number": 70}, DEV3)
    assert _code(e) == (403, "not_yours")
    _dec_row("ld1b", 74, agent="dev-3")
    card, _ = ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld1b", "number": 74}, DEV3)
    assert card["state"] == "wartet" and card["open_decisions"] == 1               # zuständig, eigene Frage
    d = _new("Zweite Karte für Owner-Link hier.")
    _dec_row("ld2", 71)
    card, _ = ks.transition(ACC, d["nr"], {"type": "link_decision", "decision_id": "ld2", "number": 71}, OWNER)
    assert card["state"] == "wartet"


def test_link_decision_agent_oeffnet_beendete_karte_nie():
    c = _new("Beendete Karte bleibt beendet hier.", who=DEV2.who())
    _finish(c["nr"])
    _dec_row("ld3", 72, agent="dev-2")
    card, _ = ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld3", "number": 72}, DEV2)
    assert card["state"] == "beendet" and card["proof"] is not None
    # Positivkontrolle: System (Owner-Weg) öffnet wie bisher
    _dec_row("ld4", 73)
    card, _ = ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "ld4", "number": 73}, SYS)
    assert card["state"] == "wartet"


def test_rechte_point_add():
    c = _new("Karte für Punkte hier anlegen.", who=DEV3.who())
    for who, err in ((DEV2, "not_yours"), (GUEST, "owner_only")):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, c["nr"], {"type": "point_add", "text": "Fremder Punkt."}, who)
        assert _code(e) == (403, err)
    assert ks.get_card(ACC, c["nr"])["points"] == []
    ks.transition(ACC, c["nr"], {"type": "point_add", "text": "Vom Zuständigen."}, DEV3)
    ks.transition(ACC, c["nr"], {"type": "point_add", "text": "Vom Owner."}, OWNER)
    ks.transition(ACC, c["nr"], {"type": "point_add", "text": "Von Delta."}, ks.Actor("delta_voice", "", "Delta"))
    assert len(ks.get_card(ACC, c["nr"])["points"]) == 3


def test_rechte_mirror_ereignis_nur_eigene():
    c = _new("Karte für direkten Spiegel hier.", who=DEV3.who())
    for who, err in ((DEV2, "not_yours"), (OWNER, "not_yours")):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, c["nr"], {"type": "mirror", "state": "in_arbeit", "text": "x"}, who)
        assert _code(e) == (403, err)
    card, _ = ks.transition(ACC, c["nr"], {"type": "mirror", "state": "in_arbeit", "text": "x"}, DEV3)
    assert card["state"] == "in_arbeit" and card["picked"]["by_key"] == "dev-3"


def test_rechte_decision_answered_revoked_nur_system():
    c = _new(who=DEV2.who())
    _decide(c["nr"], "da1")
    for t in ("decision_answered", "decision_revoked"):
        for who in (DEV2, OWNER, HELP, GUEST):
            with pytest.raises(ks.KanbanError) as e:
                ks.transition(ACC, c["nr"], {"type": t, "decision_id": "da1", "number": 50, "verdict": "yes"}, who)
            assert _code(e)[0] == 403
    _, evs = ks.transition(ACC, c["nr"], {"type": "decision_answered", "decision_id": "da1", "number": 50,
                                          "verdict": "yes"}, SYS)
    assert any(e.get("task_event") == "decision_answered" for e in evs)


# --- Runde 2: on_decision idempotent (Gegenprüfung Punkt 5) ----------------------------------

def test_on_decision_nach_resolve_pending_keine_zweite_antwort():
    _seen(ACC, "werkbank: dev-2", "werkbank: dev-2", "agent", "r")
    _seen(ACC, "laptop: dev-2", "laptop: dev-2", "agent", "r")
    r = ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", "dev-2"))
    ks.link_pending(ACC, r["pending_id"], "idem1", number=58)
    ks.resolve_pending(ACC, "idem1", "option", 0, ks.origin("owner", "click", ""))
    n = len(ks.events(ACC, r["nr"]))
    d = ks.get_decision(ACC, "idem1")
    evs = _ond(ACC, "r", {**d, "id": "idem1", "agent": "Kanban", "state": "decided", "verdict": "option",
                          "option": 0, "via": "click"}, "decided")
    assert evs == [] and len(ks.events(ACC, r["nr"])) == n
    answered = [e for e in ks.events(ACC, r["nr"]) if e["action"] == "decision_answered"]
    assert len(answered) == 1


def test_on_decision_decided_zweimal_eine_verlaufszeile():
    c = _new(who=DEV2.who())
    item = _decide(c["nr"], "idem2")
    item.update(state="decided", verdict="yes", via="click")
    _ond(ACC, "room-1", item, "decided")
    _ond(ACC, "room-1", item, "decided")
    assert len([e for e in ks.events(ACC, c["nr"]) if e["action"] == "decision_answered"]) == 1


# --- Runde 2: nur eigene Agenten (Inhaber, Karte 39, Schnittstellen 10d) ----------------------

def test_fremder_agent_task_befehle_abgelehnt_eigener_erlaubt():
    c = _new("Preisseite: neue Preisstufen live schalten.")
    for ev in ({"type": "pick"}, {"type": "update", "note": "x"}, {"type": "done", "proof": "pr:1"},
               {"type": "release"}, {"type": "point_add", "text": "x"}, {"type": "mark", "mark": "neu"},
               {"type": "mirror", "state": "in_arbeit", "text": "x"}):
        for who in (GAST, GAST_HELP):
            with pytest.raises(ks.KanbanError) as e:
                ks.transition(ACC, c["nr"], ev, who)
            assert _code(e) == (403, "not_owner_agent"), ev
    with pytest.raises(ks.KanbanError) as e:
        ks.list_cards(ACC, GAST, "all")
    assert _code(e) == (403, "not_owner_agent")
    card = ks.get_card(ACC, c["nr"])
    assert card["picked"] is None and card["version"] == 1
    # Positivkontrolle: eigener Agent
    assert [x["nr"] for x in ks.list_cards(ACC, DEV2, "all")] == [c["nr"]]
    for ev in ({"type": "pick"}, {"type": "update", "note": "x"}, {"type": "release"}):
        ks.transition(ACC, c["nr"], ev, DEV2)
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    card, _ = ks.transition(ACC, c["nr"], {"type": "done", "proof": "pr:1"}, DEV2)
    assert card["state"] == "beendet"


def test_owner_agent_nie_aus_dem_request():
    a = ks.actor({"kind": "agent", "key": "dev-2", "label": "dev-2", "owner_agent": True})
    assert a.owner_agent is False
    c = _new(who=DEV2.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick", "owner_agent": True},
                      {"kind": "agent", "key": "dev-2", "owner_agent": True})
    assert _code(e) == (403, "not_owner_agent")
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)                           # Positivkontrolle


def test_fremder_agent_kein_spiegel_keine_anmeldung():
    with pytest.raises(ks.KanbanError) as e:
        ks.mirror(ACC, GAST, "doing", "Gast baut etwas Eigenes hier.")
    assert _code(e) == (403, "not_owner_agent")
    with pytest.raises(ks.KanbanError):
        ks.mirror(ACC, GAST_HELP, "open", "Gast-Helfer plant etwas hier.")
    assert ks.list_cards(ACC, OWNER, "all") == [] and ks.known_agents(ACC) == []
    assert ks.seen(ACC, "gast-bot", "gast-bot", "agent", "r") == []
    assert ks.known_agents(ACC) == []                                             # nie Zuständigen-Kandidat
    # Positivkontrolle
    r = ks.mirror(ACC, DEV2, "doing", "dev-2 baut etwas Eigenes hier.")
    assert r["result"] == "created" and [a["key"] for a in ks.known_agents(ACC)] == ["dev-2"]


def test_fremder_agent_keine_karten_aus_seinen_entscheidungen():
    c = _new(who=DEV2.who())
    item = {"id": "g1", "number": 80, "op": "op", "agent": "gast-bot", "question": "Blau oder Grün?",
            "options": ["Blau", "Grün"], "created": 1.0, "state": "open", "card": c["nr"]}
    assert ks.on_decision(ACC, "room-1", item, "created") == []
    assert ks.get_card(ACC, c["nr"])["state"] == "beauftragt"
    free = {**item, "id": "g2", "card": None}
    ks.on_decision(ACC, "room-1", free, "created")
    ks.on_decision(ACC, "room-1", {**free, "state": "decided", "verdict": "option", "option": 0,
                                   "via": "click"}, "decided")
    assert len(ks.list_cards(ACC, OWNER, "all")) == 1                             # keine aus_entscheidung
    assert ks.get_decision(ACC, "g2") is None
    # Positivkontrolle: eigener Agent erzeugt die Karte aus der Entscheidung
    own = {**free, "id": "o2", "agent": "dev-2"}
    _ond(ACC, "room-1", own, "created")
    _ond(ACC, "room-1", {**own, "state": "decided", "verdict": "option", "option": 0, "via": "click"}, "decided")
    assert len(ks.list_cards(ACC, OWNER, "all")) == 2


def test_helper_task_nur_an_eigene_agenten():
    c = _new("Karte für den Helfer Strategie hier.")
    card, evs = ks.transition(ACC, c["nr"], {"type": "assign", "assignee": HELP.who()}, OWNER)
    assert any(e.get("task_event") == "assigned" for e in evs)
    assert ks.task_events_for(ACC, GAST_HELP, evs) == []
    assert ks.task_events_for(ACC, GAST, evs) == []
    got = ks.task_events_for(ACC, HELP, evs)                                      # Positivkontrolle
    assert [e["task_event"] for e in got] == ["assigned"] and got[0]["nr"] == c["nr"]
    assert ks.task_events_for(ACC, DEV3, evs) == []                               # nicht zuständig


# --- Runde 3: Repro der Gegenprüfung (rot auf 843c249) ---------------------------------------

def test_p1_frueherer_pick_oeffnet_fremde_fertige_karte_nie():
    c = _new("P1: erst dev-2, dann vom Owner an dev-3, dev-3 fertig.", who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    ks.transition(ACC, c["nr"], {"type": "release"}, DEV2)
    ks.transition(ACC, c["nr"], {"type": "assign", "assignee": DEV3.who()}, OWNER)
    _finish(c["nr"], DEV3)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)                     # früherer Picker
    assert _code(e) == (403, "not_yours")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "beendet" and card["assignee"]["key"] == "dev-3" and card["proof"]
    for ev in ({"type": "point_add", "text": "Neuer Punkt."}, {"type": "mark", "mark": "neu"}):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, c["nr"], ev, DEV2)
        assert _code(e) == (403, "not_yours")
    # Positivkontrolle: der aktuelle Zuständige öffnet wieder, Picker gleich Zuständiger
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    assert card["state"] == "in_arbeit" and card["picked"]["by_key"] == card["assignee"]["key"] == "dev-3"


def test_p2_schluessel_ohne_art_und_leer_gibt_keine_rechte():
    c = _new("P2: Karte von dev-2 gepickt.", who=DEV2.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    imposters = (ks.Actor("guest", "dev-2", "dev-2", "click"), ks.Actor("system", "dev-2", "dev-2", "api"))
    for who in imposters:
        for ev in ({"type": "update", "note": "x"}, {"type": "done", "proof": "pr:1"}, {"type": "release"}):
            with pytest.raises(ks.KanbanError) as e:
                ks.transition(ACC, c["nr"], ev, who)
            assert _code(e)[0] == 403, (who, ev)
    free = _new("P2: freie Karte ohne Zuständigen.")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, free["nr"], {"type": "pick"}, ks.Actor("agent", "", "", "cli", owner_agent=True))
    assert _code(e) == (400, "invalid_actor")
    for kind in ("guest", "owner"):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, free["nr"], {"type": "release"}, ks.Actor(kind, "", "", "api"))
        assert _code(e) == (400, "invalid_actor")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "in_arbeit" and card["picked"]["by_key"] == "dev-2"
    assert ks.get_card(ACC, free["nr"])["picked"] is None
    ks.transition(ACC, c["nr"], {"type": "update", "note": "Positivkontrolle."}, DEV2)


def test_p3_link_decision_nie_fremde_entscheidung_an_eigene_karte():
    mine = _new("P3: Karte von dev-2 hier.", who=DEV2.who())
    other = _new("P3: Karte von dev-3 wartet hier.", who=DEV3.who())
    _decide(other["nr"], "p3-d", number=90, sender_agent="dev-3")
    assert ks.get_card(ACC, other["nr"])["state"] == "wartet"
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, mine["nr"], {"type": "link_decision", "decision_id": "p3-d", "number": 90}, DEV2)
    assert _code(e) == (403, "not_yours")
    assert ks.get_card(ACC, other["nr"])["state"] == "wartet"
    assert ks.get_card(ACC, other["nr"])["open_decisions"] == 1
    assert ks.get_card(ACC, mine["nr"])["open_decisions"] == 0
    # fremde, noch freie Entscheidung (Absender dev-9) auch nicht
    _dec_row("p3-free", 91)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, mine["nr"], {"type": "link_decision", "decision_id": "p3-free", "number": 91}, DEV2)
    assert _code(e) == (403, "not_yours")
    # Positivkontrolle: eigene Entscheidung an eigene Karte
    _ond(ACC, "room-1", {"id": "p3-own", "number": 92, "op": "op", "agent": "dev-2", "question": "Frei?",
                         "options": ["Ja", "Nein"], "created": 1.0, "state": "open"}, "created")
    card, _ = ks.transition(ACC, mine["nr"], {"type": "link_decision", "decision_id": "p3-own", "number": 92},
                            DEV2)
    assert card["state"] == "wartet" and card["open_decisions"] == 1


def test_p4_on_decision_ohne_absender_nie_als_system():
    c = _new("P4: Karte von dev-2 ist fertig.", who=DEV2.who())
    _finish(c["nr"])
    item = {"id": "p4-d", "number": 93, "op": "op", "question": "Weiter?", "options": ["Ja", "Nein"],
            "created": 1.0, "state": "open", "card": c["nr"]}
    with pytest.raises(ks.KanbanError) as e:
        ks.on_decision(ACC, "room-1", item, "created", owner_agent=True)
    assert _code(e) == (400, "invalid_actor")
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "beendet" and card["proof"] and card["open_decisions"] == 0
    # Positivkontrolle: mit Absender verknüpft der Store (ohne Wiederöffnen der fertigen Karte)
    _ond(ACC, "room-1", {**item, "id": "p4-ok", "agent": "dev-2"}, "created")
    assert ks.get_decision(ACC, "p4-ok")["card_id"] is not None
    assert ks.get_card(ACC, c["nr"])["state"] == "beendet"


# --- Runde 3: Rechte-Matrix (jede Zeile von ks.RIGHTS x jede Rolle) ---------------------------

DEV4 = ks.Actor("agent", "dev-4", "dev-4", "cli", owner_agent=True)      # eigener, nie beteiligt
ROLLEN = {
    "owner": OWNER,
    "system": SYS,
    "delta": ks.Actor("delta_voice", "", "Delta", "voice"),
    "zustaendig": DEV2,                                                  # aktueller assignee + picker
    "nicht_zustaendig": DEV4,
    "frueherer_picker": DEV3,                                            # hat früher gepickt
    "fremder_agent": GAST,                                               # owner_agent=False
    "guest": GUEST,
    "leere_id": ks.Actor("agent", "", "", "cli", owner_agent=True),
}
OK = None
NY, OO, AP = (403, "not_yours"), (403, "owner_only"), (409, "already_picked")
NOA, IA, CC = (403, "not_owner_agent"), (400, "invalid_actor"), (409, "card_closed")


def _row(*vals):
    assert len(vals) == len(ROLLEN)
    return dict(zip(ROLLEN, vals, strict=True))


#                       owner system delta zust. nicht früher fremd guest leer
_OWNER_ONLY = _row(OK, OO, OO, OO, OO, OO, NOA, OO, IA)
_HOLDER = _row(OK, NY, NY, OK, NY, NY, NOA, NY, IA)
ERWARTET = {
    "list": _row(OK, OK, OK, OK, OK, OK, NOA, OO, IA),
    "create": _row(OK, OK, OK, OO, OO, OO, NOA, OO, IA),
    "mirror_create": _row(NY, NY, NY, OK, OK, OK, NOA, NY, IA),
    "relay_create": _row(NY, NY, NY, OK, OK, OK, NOA, NY, IA), "relay_point": _row(NY, NY, NY, OK, OK, OK, NOA, NY, IA),
    "relay_link": _row(NY, NY, NY, OK, OK, OK, NOA, NY, IA), "relay_list": _row(NY, NY, NY, OK, OK, OK, NOA, NY, IA),
    "pick": _row(NY, NY, NY, OK, AP, AP, NOA, NY, IA),
    "update": _HOLDER, "done": _HOLDER, "release": _HOLDER,
    "mirror": _row(NY, NY, NY, OK, NY, NY, NOA, NY, IA),
    "move": _OWNER_ONLY, "assign": _OWNER_ONLY, "reopen": _OWNER_ONLY, "discard": _OWNER_ONLY,
    "title": _OWNER_ONLY, "correct": _OWNER_ONLY, "merge": _OWNER_ONLY, "owner_cmd": _OWNER_ONLY,
    "close": _row(OK, OK, OO, OO, OO, OO, NOA, OO, IA),
    "mark": _row(OK, OK, OO, OK, NY, NY, NOA, OO, IA),
    "unmark": _row(OK, OK, OO, OK, NY, NY, NOA, OO, IA),
    "point_add": _row(OK, OK, OK, OK, NY, NY, NOA, OO, IA),
    "link_decision": _row(OK, OK, OO, OK, NY, NY, NOA, OO, IA),
    "decision_answered": _row(OO, OK, OO, OO, OO, OO, NOA, OO, IA),
    "decision_revoked": _row(OO, OK, OO, OO, OO, OO, NOA, OO, IA),
    "propose": _row(OO, OO, OK, OO, OO, OO, NOA, OO, IA),
    "resolve_pending": _row(OK, OK, OK, OO, OO, OO, NOA, OO, IA),
    "link_pending": _row(OO, OK, OK, OO, OO, OO, NOA, OO, IA),          # nur Hub-Pfad (system, delta)
    "delete": _row(OK, OK, OO, OO, OO, OO, NOA, OO, IA),
    # Ziele (goals.py): Agenten nur eigene, nie Gäste; Umordnen nur Mensch/Delta, Löschen nur der Inhaber
    "goal_write": _row(OK, OO, OK, OK, OK, OK, NOA, OO, IA),
    "goal_assign": _row(OK, OO, OK, OO, OO, OO, NOA, OO, IA),
    "goal_delete": _OWNER_ONLY,
    # Leitsterne: anlegen, Zustand, Pin nur per Klick des Inhabers; lesen, binden, vorschlagen auch eigene Agenten
    "goal_create": _OWNER_ONLY, "goal_close": _OWNER_ONLY, "goal_pin": _OWNER_ONLY,
    "goal_read": _row(OK, OO, OK, OK, OK, OK, NOA, OO, IA),
    "goal_bind": _row(OK, OO, OK, OK, OK, OK, NOA, OO, IA),
    "goal_propose": _row(OK, OO, OK, OK, OK, OK, NOA, OO, IA),
}
# Zusatzfälle derselben Tabellenzeilen (andere Karte bzw. anderer Kontext)
SZENARIEN = {
    "pick@fertig": ("pick", _row(NY, NY, NY, OK, NY, NY, NOA, NY, IA)),         # Wiederöffnen
    "pick@closed": ("pick", _row(NY, NY, NY, CC, CC, CC, NOA, NY, IA)),         # closed nie
    "mark:verworfen": ("mark", _row(OK, OO, OO, OO, OO, OO, NOA, OO, IA)),
    "mark:verwaist": ("mark", _row(OK, OK, OO, OO, OO, OO, NOA, OO, IA)),
    "link_decision@fremde": ("link_decision", _row(OK, OK, OO, NY, NY, NY, NOA, OO, IA)),
}


def test_rechte_tabelle_vollstaendig_erwartet():
    assert set(ERWARTET) == set(ks.RIGHTS)                    # jede Zeile hat eine Erwartung
    assert set(ks.RIGHTS) >= ks.TRANSITIONS
    for exp in ERWARTET.values():
        assert set(exp) == set(ROLLEN)


def _matrix_karte(fertig=False, closed=False):
    """Karte bei dev-2 (assignee = picker), dev-3 hat sie früher gepickt und freigegeben."""
    c = _new("Matrix: Karte für die Rechteprüfung hier.", who=DEV3.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV3)
    ks.transition(ACC, c["nr"], {"type": "release"}, DEV3)
    ks.transition(ACC, c["nr"], {"type": "assign", "assignee": DEV2.who()}, OWNER)
    ks.transition(ACC, c["nr"], {"type": "pick"}, DEV2)
    if fertig or closed:
        ks.transition(ACC, c["nr"], {"type": "done", "proof": "pr:7"}, DEV2)
    if closed:
        ks.transition(ACC, c["nr"], {"type": "close", "decision_id": "mx-dn", "number": 99, "origin": CLICK}, OWNER)
    return c["nr"]


def _intern(nr):
    with ks._ro() as c:
        return ks._load(c, ACC, nr)


def _dec(did, agent, card=None):
    _ond(ACC, "room-1", {"id": did, "number": 3, "op": "op", "agent": agent, "question": "Matrix Frage?",
                         "options": ["Ja", "Nein"], "created": 1.0, "state": "open", "card": card}, "created")
    with ks._ro() as c:
        return c.execute("SELECT card_id, asked_by, asked_key FROM kanban_decision WHERE account = ? AND"
                         " decision_id = ?", (ACC, did)).fetchone()


@pytest.mark.parametrize("rolle", list(ROLLEN))
@pytest.mark.parametrize("fall", [*ERWARTET, *SZENARIEN])
def test_rechte_matrix(fall, rolle):
    action, exp = SZENARIEN[fall] if fall in SZENARIEN else (fall, ERWARTET[fall][rolle])
    if fall in SZENARIEN:
        exp = exp[rolle]
    nr = _matrix_karte(fertig=fall == "pick@fertig", closed=fall == "pick@closed")
    ctx = {"mark": {"mark:verworfen": "verworfen", "mark:verwaist": "verwaist"}.get(fall, "neu")}
    if action == "link_decision":
        if fall == "link_decision@fremde":
            other = _new("Matrix: andere Karte von dev-3 hier.", who=DEV3.who())
            ctx["decision"] = _dec("mx-f", "dev-3", other["nr"])
            assert ctx["decision"]["card_id"] is not None
        else:
            ctx["decision"] = _dec("mx-d", "dev-2")
    err = ks.authorize(ROLLEN[rolle], action, _intern(nr), ctx)
    got = None if err is None else (err.code, err.error)
    assert got == exp, (fall, rolle, got, exp)


def test_authorize_wird_von_jedem_uebergang_aufgerufen(monkeypatch):
    seen: list[str] = []
    real = ks.authorize

    def spy(actor, action, card=None, ctx=None):
        seen.append(action)
        return real(actor, action, card, ctx)
    monkeypatch.setattr(ks, "authorize", spy)
    ks.list_cards(ACC, OWNER, "all")
    c = _new("Spion: alle Übergänge einmal durchlaufen.", who=DEV2.who())
    nr = c["nr"]
    for ev in ({"type": "pick"}, {"type": "update", "note": "x"}, {"type": "release"}, {"type": "pick"},
               {"type": "point_add", "text": "Punkt eins hier."}, {"type": "mark", "mark": "neu"},
               {"type": "unmark", "mark": "neu"}):
        ks.transition(ACC, nr, ev, DEV2)
    ks.transition(ACC, nr, {"type": "mirror", "state": "beendet", "text": "LIVE fertig."}, DEV2)
    ks.transition(ACC, nr, {"type": "move", "state": "in_arbeit"}, OWNER)
    ks.transition(ACC, nr, {"type": "done", "proof": "pr:1"}, DEV2)
    ks.transition(ACC, nr, {"type": "title", "title": "Spion: neuer Titel hier."}, OWNER)
    ks.transition(ACC, nr, {"type": "assign", "assignee": DEV3.who()}, OWNER)
    ks.transition(ACC, nr, {"type": "discard"}, OWNER)
    ks.transition(ACC, nr, {"type": "reopen"}, OWNER)
    ks.transition(ACC, nr, {"type": "correct", "title": "Spion: korrigiert hier."}, OWNER, now=c["updated_at"])
    ks.transition(ACC, _new("Spion: Karte zum Zusammenlegen hier.")["nr"], {"type": "merge", "into": nr}, OWNER)
    item = {"id": "spy-d", "number": 5, "op": "op", "agent": "dev-3", "question": "Spion Frage?",
            "options": ["Ja", "Nein"], "created": 1.0, "state": "open", "card": nr}
    _ond(ACC, "room-1", item, "created")                                       # link_decision
    _ond(ACC, "room-1", {**item, "state": "decided", "verdict": "yes", "via": "click"}, "decided")
    _ond(ACC, "room-1", {**item, "state": "revoked"}, "revoked")
    ks.transition(ACC, nr, {"type": "close", "decision_id": "spy-dn", "number": 6, "origin": CLICK}, OWNER)
    ks.mirror(ACC, DEV2, "doing", "Spion: dev-2 baut etwas Neues hier.")
    ks.task_move(ACC, "r", {"nr": nr, "state": "beendet", "actor_kind": "owner"})
    r = ks.propose(ACC, "r", _prop("Spion: dev-2 baut etwas Neues hier."))
    ks.link_pending(ACC, r["pending_id"], "spy-p", number=7)
    ks.resolve_pending(ACC, "spy-p", "option", 1, CLICK)
    ks.relay_list(ACC, DEV2)
    rc = ks.relay_create(ACC, DEV2, "Spion: relay Karte hier.", "Spion: relay Karte hier.")["card"]["nr"]
    ks.relay_point(ACC, DEV2, rc, "Spion: relay Punkt hier.")
    with pytest.raises(ks.KanbanError):      # spy-d hängt schon an nr; authorize lief vorher
        ks.relay_link(ACC, DEV2, rc, "spy-d")
    ks.delete_agent_cards(ACC, "niemand")
    ks.delete_card(ACC, nr)
    ks.delete_account("acc-andere")
    from agent import goals
    g = goals.create_goal(ACC, "Spion: Ziel für die Rechteprüfung", actor=OWNER)["goal"]["nr"]   # goal_create
    goals.update_goal(ACC, g, {"title": "Spion: Ziel umbenannt hier"}, actor=OWNER)             # goal_write
    goals.update_goal(ACC, g, {"pinned": True}, actor=OWNER)                                    # goal_pin
    goals.set_room_goals(ACC, "room-1", [g], actor=OWNER)                                       # goal_bind
    goals.propose(ACC, "room-1", actor=OWNER, nr=g, state="erreicht")                           # goal_propose
    goals.update_goal(ACC, g, {"state": "offen"}, actor=OWNER)                                  # goal_close
    ks._allow(OWNER, "goal_read")      # goal_read prüfen nur goals_routes (GET /api/bridge/goals, MCP goals)
    goals.assign(ACC, "card", _new("Spion: Karte für das Ziel hier.")["nr"], g, actor=OWNER)     # goal_assign
    goals.delete_goal(ACC, g, actor=OWNER)                                                       # goal_delete
    assert set(ks.RIGHTS) <= set(seen), set(ks.RIGHTS) - set(seen)


# --- Runde 4: Gegenprüfung (je Punkt ein Test, vorher rot) ------------------------------------

GAST_ITEM = {"id": "g1", "number": 60, "op": "gast-op", "agent": "Kanban", "sender": "Kanban",
             "question": "Soll die Testnummer das Handy sein?", "options": ["Ja", "Nein"], "created": 1.0,
             "state": "open"}


def test_r4_1_gast_name_kanban_hebelt_owner_agent_nicht_aus():
    assert ks.on_decision(ACC, "r", GAST_ITEM, "created", who_key="gast-bot", owner_agent=False) == []
    assert ks.get_decision(ACC, "g1") is None                       # nichts gespeichert
    done = {**GAST_ITEM, "state": "decided", "verdict": "yes", "via": "click"}
    assert ks.on_decision(ACC, "r", done, "decided", owner_agent=False) == []
    assert ks.list_cards(ACC, OWNER, "all") == [] and ks.get_decision(ACC, "g1") is None
    # Zeile eines eigenen Agenten, der sich "Kanban" nennt, ist KEINE Kanban-Frage: der Gast
    # kann sie nicht beantworten, der Owner-Weg legt die Karte an (Positivkontrolle).
    _ond(ACC, "r", {**GAST_ITEM, "id": "g3", "op": "op-dev2"}, "created")
    assert ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "g3", "state": "decided", "verdict": "yes", "via": "click"},
                          "decided", owner_agent=False) == []
    assert ks.list_cards(ACC, OWNER, "all") == []
    _ond(ACC, "r", {**GAST_ITEM, "id": "g3", "state": "decided", "verdict": "yes", "via": "click"}, "decided")
    assert len(ks.list_cards(ACC, OWNER, "all")) == 1
    # Positivkontrolle: serverseitiges Kennzeichen (kanban_ask=True vom Hub) gilt auch ohne owner_agent
    ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "g2"}, "created", owner_agent=False, kanban_ask=True)
    assert ks.get_decision(ACC, "g2")["asked_by"] == "Kanban"


def _freigabe(title="Alle Testkonten in der Datenbank löschen."):
    return ks.propose(ACC, "r", _prop(title), gate={"sensitive": True})


def test_r4_2_link_pending_fremde_entscheidung_409_unveraendert():
    _ond(ACC, "r", {"id": "fremd", "number": 61, "op": "op", "agent": "dev-9", "question": "Frei?",
                    "options": ["Ja", "Nein"], "created": 1.0, "state": "open"}, "created")
    before = ks.get_decision(ACC, "fremd")
    r = _freigabe()
    with pytest.raises(ks.KanbanError) as e:
        ks.link_pending(ACC, r["pending_id"], "fremd", number=61)
    assert _code(e) == (409, "invalid_transition")
    assert ks.get_decision(ACC, "fremd") == before
    assert ks.get_card(ACC, r["nr"])["state"] != "wartet"
    assert [p["decision_id"] for p in ks.pending(ACC)] == [""]
    # Positivkontrolle: freie Id
    ks.link_pending(ACC, r["pending_id"], "frei", number=62)
    assert ks.get_card(ACC, r["nr"])["state"] == "wartet"
    # dasselbe pending nochmal: idempotent; ein zweites pending auf dieselbe Id: 409
    ks.link_pending(ACC, r["pending_id"], "frei", number=62)
    r2 = _freigabe("Kundenliste exportieren und an alle Kunden verschicken.")
    with pytest.raises(ks.KanbanError) as e:
        ks.link_pending(ACC, r2["pending_id"], "frei", number=62)
    assert _code(e) == (409, "invalid_transition")


def test_r4_2_link_pending_haengt_um_und_alte_karte_verlaesst_wartet():
    old = _new("Alte Karte wartet auf die Kanban-Frage hier.", who=DEV2.who())
    ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "hk"}, "created", owner_agent=False, kanban_ask=True)
    ks.transition(ACC, old["nr"], {"type": "link_decision", "decision_id": "hk", "number": 62}, OWNER)
    assert ks.get_card(ACC, old["nr"])["state"] == "wartet"
    r = _freigabe()
    ks.link_pending(ACC, r["pending_id"], "hk", number=62)
    assert ks.get_card(ACC, r["nr"])["state"] == "wartet"
    assert ks.get_card(ACC, old["nr"])["state"] != "wartet"
    assert ks.wartet_violations(ACC) == []
    assert ks.get_decision(ACC, "hk")["card_id"] == _intern(r["nr"])["id"]
    assert ks.get_decision(ACC, "hk")["kanban_kind"] == "freigabe"


def test_r4_2_link_pending_nur_hub_pfad(monkeypatch):
    seen = []
    real = ks.authorize
    monkeypatch.setattr(ks, "authorize", lambda a, act, c=None, x=None: (seen.append((a.kind, act)), real(a, act, c, x))[1])
    r = _freigabe()
    ks.link_pending(ACC, r["pending_id"], "hub1", number=63)
    assert ("system", "link_pending") in seen
    monkeypatch.setattr(ks, "authorize", lambda *a, **k: ks.KanbanError(403, "owner_only"))
    with pytest.raises(ks.KanbanError):
        ks.link_pending(ACC, r["pending_id"], "hub2", number=64)
    assert ks.get_decision(ACC, "hub2") is None


def _ambig_assign():
    _seen(ACC, "werkbank: dev-2", "werkbank: dev-2", "agent", "r")
    _seen(ACC, "laptop: dev-2", "laptop: dev-2", "agent", "r")
    return ks.propose(ACC, "r", _prop("voicehook CLI: task pick bauen und testen.", "dev-2"))


def test_r4_3_ask_assignee_setzt_picked_zurueck_und_wartet_ohne_zustaendigen_ist_nicht_pickbar():
    r = _ambig_assign()
    fremd = ks.Actor("agent", "dev-3", "dev-3", "cli", owner_agent=True)
    ks.transition(ACC, r["nr"], {"type": "pick"}, fremd)               # vor der Rückfrage gepickt
    ks.link_pending(ACC, r["pending_id"], "as9", number=65)
    assert ks.get_card(ACC, r["nr"])["picked"]["by_key"] == "dev-3"
    ks.resolve_pending(ACC, "as9", "option", 1, CLICK)
    card = ks.get_card(ACC, r["nr"])
    assert card["assignee"]["key"] == "werkbank: dev-2" and card["picked"] is None
    with pytest.raises(ks.KanbanError) as e:                            # dev-3 hat keine Rechte mehr
        ks.transition(ACC, r["nr"], {"type": "update", "note": "x"}, fremd)
    assert _code(e) == (403, "not_yours")
    # ungezuweisene wartet-Karte: nicht pickbar; Positivkontrolle: nach Zuweisung pickt der Zuständige
    r2 = _freigabe()
    ks.link_pending(ACC, r2["pending_id"], "fg9", number=66)
    assert ks.get_card(ACC, r2["nr"])["assignee"] is None and ks.get_card(ACC, r2["nr"])["state"] == "wartet"
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, r2["nr"], {"type": "pick"}, DEV2)
    assert _code(e) == (403, "not_yours")
    ks.transition(ACC, r2["nr"], {"type": "assign", "assignee": DEV2.who()}, OWNER)
    assert ks.transition(ACC, r2["nr"], {"type": "pick"}, DEV2)[0]["picked"]["by_key"] == "dev-2"


def test_r4_4_schluessel_werden_zentral_normalisiert():
    assert ks.ActorId("agent", " dev-2\t").id == "dev-2"
    a = ks.Actor("agent", "dev-2 ", "dev-2", "cli", owner_agent=True)
    assert a.key == "dev-2" and a.ident == DEV2.ident and a.who()["key"] == "dev-2"
    c = ks.create_card(ACC, "Normalisierung: Karte für dev-2 hier.", actor=OWNER,
                       assignee={"key": " dev-2 ", "label": "dev-2"})
    assert c["assignee"]["key"] == "dev-2"
    card, _ = ks.transition(ACC, c["nr"], {"type": "pick"}, a)
    assert card["picked"]["by_key"] == "dev-2" and card["assignee"]["key"] == "dev-2"
    ks.transition(ACC, c["nr"], {"type": "update", "note": "Positivkontrolle."}, DEV2)
    # ein anderer Schlüssel bleibt ein anderer Agent, auch mit Leerzeichen
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "update", "note": "x"},
                      ks.Actor("agent", " dev-3 ", "dev-3", "cli", owner_agent=True))
    assert _code(e) == (403, "not_yours")
    ks.seen(ACC, "  dev-5 ", "dev-5", owner_agent=True)
    assert "dev-5" in [x["key"] for x in ks.known_agents(ACC)]


def test_r4_5_helfer_und_agent_sind_getrennte_identitaeten():
    assert ks.Actor("helper", "h\nx").ident == ks.ActorId("helper", "h\nx")
    assert ks.Actor("agent", "h\nx").ident != ks.Actor("helper", "h\nx").ident
    as_agent = ks.Actor("agent", HELP.key, "Strategie", "cli", owner_agent=True)     # gleicher Schlüssel, Art agent
    c = _new("Helfer: Karte für den Strategie-Helfer hier.", who=HELP.who())
    ks.transition(ACC, c["nr"], {"type": "pick"}, HELP)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "update", "note": "x"}, as_agent)
    assert _code(e) == (403, "not_yours")
    ks.transition(ACC, c["nr"], {"type": "update", "note": "Positivkontrolle."}, HELP)
    c2 = _new("Agent: Karte für den Agenten mit demselben Schlüssel.", who=as_agent.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c2["nr"], {"type": "pick"}, HELP)
    assert _code(e) == (403, "helper_scope")
    assert ks.transition(ACC, c2["nr"], {"type": "pick"}, as_agent)[0]["picked"]["by_key"] == HELP.key


def test_r4_6_delta_voice_hat_bei_resolve_pending_keine_owner_rechte():
    r = _ambig_assign()
    ks.link_pending(ACC, r["pending_id"], "as7", number=67)
    voice = ks.origin("delta_voice", "voice", "Delta")
    with pytest.raises(ks.KanbanError) as e:
        ks.resolve_pending(ACC, "as7", "option", 1, voice)
    assert _code(e) == (403, "owner_only")
    card = ks.get_card(ACC, r["nr"])
    assert card["assignee"] is None and card["state"] == "wartet"
    assert [p["resolved_at"] for p in ks.pending(ACC)] == [None]
    ks.resolve_pending(ACC, "as7", "option", 1, CLICK)                # Positivkontrolle: Owner-Klick
    assert ks.get_card(ACC, r["nr"])["assignee"]["key"] == "werkbank: dev-2"
    # Delta darf weiterhin, was in RIGHTS steht: Punkt anhängen (ask_merge Option 1)
    ks.propose(ACC, "r", _prop("Preisseite: Preisstufen zuerst monatlich zeigen lassen."))
    b = ks.propose(ACC, "r", _prop("Preisseite: Jahresrabatt groß neben den Preisstufen zeigen."))
    assert b["result"] == "ask_merge"
    ks.link_pending(ACC, b["pending_id"], "mg7", number=68)
    assert ks.resolve_pending(ACC, "mg7", "option", 1, voice)["result"] == "point_added"


_SQL_WRITE = r"(INSERT INTO|UPDATE|DELETE FROM)\s+kanban_(card|decision)\b|\b_save\(|\b_new_card\(|\bdelete_card\(|\"kanban_(card|decision)\""
# Jede Funktion, die kanban_card oder kanban_decision schreibt (hart kodiert, gegen den Modultext abgeglichen).
# authorize: läuft vor dem Schreiben durch ks.authorize (Test unten mit Dauer-Ablehnung);
# gate: Owner/System-Pfad ohne Actor (Entscheidungszeilen des Hubs), Sperre ist owner_agent bzw. kanban_ask;
# low: Schreib-Helfer, nur über die Funktionen dieser Liste erreichbar.
WRITE_PATHS = {
    "_save": "low", "_new_card": "low", "_apply": "low", "_after_unlink": "low", "_seen": "low",
    "_mirror_open": "low", "_card_from_decision": "low", "_resolve": "low", "create": "low", "_mirror_card": "authorize",
    "create_card": "authorize", "delete_card": "authorize", "delete_agent_cards": "authorize",
    "delete_account": "authorize", "_transition": "authorize", "orphan_check": "authorize",
    "link_pending": "authorize", "relay_create": "authorize", "relay_point": "authorize",
    "relay_link": "authorize", "propose": "authorize",
    "_upsert_decision": "gate", "on_decision": "gate",
}


def test_r4_7_schreibpfade_liste_stimmt_mit_modul_ueberein():
    import ast
    import inspect
    import re
    src = inspect.getsource(ks)
    found = {n.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)
             and re.search(_SQL_WRITE, ast.get_source_segment(src, n))} - {"connect", "init_schema", "_migrate_v1"}   # Schema-Migration
    assert found == set(WRITE_PATHS), (found ^ set(WRITE_PATHS))


def _tables():
    with ks._ro() as c:
        return ([tuple(r) for r in c.execute("SELECT * FROM kanban_card ORDER BY id")],
                [tuple(r) for r in c.execute("SELECT * FROM kanban_decision ORDER BY decision_id")])


def test_r4_7_jeder_schreibpfad_scheitert_an_der_pruefstelle_ohne_zu_schreiben(monkeypatch):
    a = _new("Schreibpfade: Karte von dev-2 hier.", who=DEV2.who())
    b = _new("Schreibpfade: zweite Karte von dev-2 hier.", who=DEV2.who())
    ks.transition(ACC, a["nr"], {"type": "pick"}, DEV2)
    ks.transition(ACC, a["nr"], {"type": "mark", "mark": "verwaist"}, SYS)
    fg = _freigabe()
    ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "w1"}, "created", owner_agent=False, kanban_ask=True)
    old = _tables()
    real = ks.authorize
    monkeypatch.setattr(ks, "authorize", lambda *x, **k: ks.KanbanError(403, "owner_only"))
    drivers = {
        "create_card": lambda: ks.create_card(ACC, "Nie angelegt: Schreibpfad.", actor=OWNER),
        "delete_card": lambda: ks.delete_card(ACC, a["nr"]),
        "delete_agent_cards": lambda: ks.delete_agent_cards(ACC, "dev-2"),
        "delete_account": lambda: ks.delete_account(ACC),
        "_transition": lambda: ks.transition(ACC, b["nr"], {"type": "pick"}, DEV2),
        "orphan_check": lambda: ks.orphan_check(ACC, now=1e12),
        "link_pending": lambda: ks.link_pending(ACC, fg["pending_id"], "w1", number=70),
        "_mirror_card": lambda: ks.mirror(ACC, DEV2, "doing", "Nie gespiegelt: Schreibpfad hier."),
        "propose": lambda: ks.propose(ACC, "r", _prop("Nie vorgeschlagen: Schreibpfad hier.")),
        "relay_create": lambda: ks.relay_create(ACC, DEV2, "Nie relay angelegt hier.", "Nie relay angelegt hier."),
        "relay_point": lambda: ks.relay_point(ACC, DEV2, b["nr"], "Nie relay Punkt hier."),
        "relay_link": lambda: ks.relay_link(ACC, DEV2, b["nr"], "w1"),
    }
    assert set(drivers) == {k for k, v in WRITE_PATHS.items() if v == "authorize"}
    for name, run in drivers.items():
        with pytest.raises(ks.KanbanError):
            run()
        assert _tables() == old, name
    # Positivkontrolle: ohne Ablehnung schreibt derselbe Pfad
    monkeypatch.setattr(ks, "authorize", real)
    ks.transition(ACC, b["nr"], {"type": "pick"}, DEV2)
    assert _tables() != old


def test_r4_7_gate_pfade_owner_system_only():
    """on_decision / _upsert_decision: ohne owner_agent bzw. kanban_ask schreibt nichts (Test 1);
    gespeicherte Zeilen anderer Konten bleiben unberührt."""
    ks.on_decision(ACC, "r", {**GAST_ITEM, "agent": "dev-9", "sender": "dev-9"}, "created", who_key="dev-9",
                   owner_agent=False)
    assert ks.get_decision(ACC, "g1") is None
    ks.on_decision(ACC, "r", {**GAST_ITEM, "agent": "dev-9", "sender": "dev-9"}, "created", who_key="dev-9",
                   owner_agent=True)
    assert ks.get_decision(ACC, "g1") is not None


# ---- Runde 5: Gegenprüfung P1/P2/P3 -------------------------------------------------------------
def test_r5_p1_op_kanban_vom_client_macht_keine_kanban_frage():
    # Gast waehlt LiveKit-Identity "kanban" (= Item.op): ohne Hub-Parameter nichts gespeichert
    assert ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "p1", "op": "kanban"}, "created", owner_agent=False) == []
    assert ks.get_decision(ACC, "p1") is None
    # auch fuer den eigenen Agenten ist op=kanban keine Kanban-Frage (asked_key = Absender)
    _ond(ACC, "r", {**GAST_ITEM, "id": "p1b", "op": "kanban", "agent": "dev-2"}, "created", who_key="dev-2")
    assert ks.get_decision(ACC, "p1b")["asked_key"] != ks.KANBAN_MARK
    # Positivkontrolle: nur der Hub-Parameter
    ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "p1c"}, "created", owner_agent=False, kanban_ask=True)
    assert ks.get_decision(ACC, "p1c")["asked_key"] == ks.KANBAN_MARK


def test_r5_p2_agent_label_kanban_haengt_keine_kanban_frage_und_keine_gastfrage_an():
    kag = ks.Actor("agent", "kanban", "Kanban", "api", True)
    c = _new("Karte fuer den Agenten mit Label Kanban hier.", who={"key": "kanban", "label": "Kanban"})
    ks.on_decision(ACC, "r", {**GAST_ITEM, "id": "k2", "number": 70}, "created", owner_agent=False, kanban_ask=True)
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "k2", "number": 70}, kag)
    assert _code(e)[0] == 403
    assert ks.get_decision(ACC, "k2")["card_id"] is None
    # Positivkontrolle: Owner darf umhaengen
    ks.transition(ACC, c["nr"], {"type": "link_decision", "decision_id": "k2", "number": 70}, OWNER)
    assert ks.get_decision(ACC, "k2")["card_id"] is not None


def test_r5_p3_wartet_ohne_assignee_verwaist_fremder_agent_403():
    c = _new("Wartet ohne Zustaendigen und verwaist hier.", who=DEV2.who())
    _ond(ACC, "r", {"id": "p3", "number": 71, "op": "op", "agent": "dev-2", "question": "Frage drei?",
                    "card": c["nr"], "state": "open"}, "created", who_key="dev-2")
    assert ks.get_card(ACC, c["nr"])["state"] == "wartet"
    ks.transition(ACC, c["nr"], {"type": "assign", "assignee": None}, OWNER)
    ks.transition(ACC, c["nr"], {"type": "mark", "mark": "verwaist"}, SYS)
    card = ks.get_card(ACC, c["nr"])
    assert card["state"] == "wartet" and not card["assignee"] and "verwaist" in card["marks"]
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, c["nr"], {"type": "pick"}, ks.Actor("agent", "dev-9", "dev-9", "api", True))
    assert _code(e) == (403, "not_yours")


def test_r5_p6b_gast_decided_loest_kanban_rueckfrage_nicht_auf():
    c = _new("Zuweisung offen, Gast antwortet nicht hier.", who=DEV2.who())
    with ks._tx() as conn:
        p = ks._ask(conn, ACC, "r", "Wer?", ["a"], "ask_assignee",
                    {"nr": c["nr"], "candidates": [{"key": "evil", "label": "evil"}], "mode": "ask"}, 1.0)
    ks.on_decision(ACC, "r", {"id": "d6", "number": 72, "question": "Wer?"}, "created",
                   owner_agent=False, kanban_ask=True)
    ks.link_pending(ACC, p["pending_id"], "d6", number=72)
    fake = {"id": "d6", "verdict": "option", "option": 0, "answered_by": "owner", "answered_via": "click"}
    assert ks.on_decision(ACC, "r", fake, "decided", owner_agent=False) == []
    assert ks.get_card(ACC, c["nr"])["assignee"]["key"] == "dev-2"
    bad = ks.origin("guest", "click", "Gast")
    assert ks.on_decision(ACC, "r", fake, "decided", owner_agent=False, origin=bad) == []
    assert ks.get_card(ACC, c["nr"])["assignee"]["key"] == "dev-2"
    # Positivkontrolle: Owner-Klick vom Hub
    ev = ks.on_decision(ACC, "r", fake, "decided", owner_agent=False, origin=ks.origin("owner", "click", "Inhaber"))
    assert ev and ks.get_card(ACC, c["nr"])["assignee"]["key"] == "evil"


# --- Aufräumen 30.10.2026: Zusammenlegen durch den Owner, Systemmeldungen im Spiegel -----------

def test_owner_merge_macht_punkt_und_verwirft():
    ziel = _new("Prüfkette: Regelprofil je Projekt live.")
    alt = _new("Backend baut Kontext-Prüfung vor jedem Aufruf.", who=DEV2.who())
    card, evs = ks.transition(ACC, alt["nr"], {"type": "merge", "into": ziel["nr"]}, OWNER)
    assert "verworfen" in card["marks"] and [e["action"] for e in evs] == ["merged"]
    z = ks.get_card(ACC, ziel["nr"])
    assert [(p["text"], p["done"]) for p in z["points"]] == [("Backend baut Kontext-Prüfung vor jedem Aufruf.", False)]
    assert ks.events(ACC, ziel["nr"])[-1]["action"] == "point"


def test_owner_merge_beendete_karte_wird_erledigter_punkt():
    ziel = _new("Acme: 44 Mails neu schreiben.")
    alt = _new("Acme Trockenlauf der Beispielmails.")
    ks.transition(ACC, alt["nr"], {"type": "move", "state": "beendet"}, OWNER)
    ks.transition(ACC, alt["nr"], {"type": "merge", "into": ziel["nr"]}, OWNER)
    assert ks.get_card(ACC, ziel["nr"])["points"][0]["done"] is True


def test_merge_nur_owner_und_gueltiges_ziel():
    ziel = _new("Ziel für das Zusammenlegen hier.")
    alt = _new("Karte, die zusammengelegt werden soll.", who=DEV2.who())
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, alt["nr"], {"type": "merge", "into": ziel["nr"]}, DEV2)
    assert _code(e) == (403, "owner_only")
    for bad in (alt["nr"], "3", True, None):
        with pytest.raises(ks.KanbanError) as e:
            ks.transition(ACC, alt["nr"], {"type": "merge", "into": bad}, OWNER)
        assert _code(e) == (422, "invalid_value")
    with pytest.raises(ks.KanbanError) as e:
        ks.transition(ACC, alt["nr"], {"type": "merge", "into": 999}, OWNER)
    assert _code(e) == (404, "unknown_card")
    assert "verworfen" not in ks.get_card(ACC, alt["nr"])["marks"]


@pytest.mark.parametrize("text", [
    "Call gewechselt: NEU vivid-signal-calm-4FXX (alter prime-lumen endet).",
    "Neuer Call spark-drift-quartz-BG3T.",
    "WICHTIG: Alter Call spark-drift-quartz-BG3T ist BEENDET.",
    "This session is being continued from a previous conversation that ran out of context.",
    '<cross-session-message from:"bridge:x"> Bitte prüfen',
    "<pasted_content id:\"27b9\"> Auftrag",
    "Neuer Helfer-Zugang für signal-calm-calm-KXQX importiert, Board jetzt senden.",
    "Inhaber hat dich fürs Statusboard abonniert (Call drift-calm-lunar-V5WS).",
    "Die Sitzung arbeitet gerade.",
    "Die Sitzung „Prüfarchitekt Produkt“ arbeitet gerade; die Entscheidung Nr. 26 offen.",
    "inaktiv seit 17 Min, letzter Stand: Vier Brain-Fragen brauchen dein Ja oder Nein",
    "keine Meldung seit 15 Min, letzter Stand: inaktiv seit 33 Min",
    "Arbeitet gerade am Thema Screenshot fuer Inhaber erstellen.",
])
def test_mirror_systemmeldung_wird_keine_karte(text):
    for section in ("open", "doing"):
        assert ks.mirror(ACC, DEV2, section, text) == {"result": "notice", "reason": ks.SKIP_NOTICE}
    assert ks.list_cards(ACC, OWNER, "all") == []
    assert ks.known_agents(ACC)[0]["key"] == "dev-2"        # Lebenszeichen zählt trotzdem


@pytest.mark.parametrize("text", [
    "Neuen Call-Link für Acme anlegen und testen.",      # beginnt nicht mit "neuer call"
    "Wächter: Call nicht abonniert, Ursache finden.",
    "Inhaber-Antwort #23 umsetzen: nur Probelauf, dann fragen.",
    "Lasttest: Sitzung arbeitet gerade nicht stabil, Ursache prüfen.",
])
def test_mirror_echte_aufgabe_bleibt_karte(text):        # Positivkontrolle
    assert ks.mirror(ACC, DEV2, "open", text)["result"] == "created"


@pytest.mark.parametrize("text", ["...", "…", "·", "-", "{}", "[]", "''", '""', "null", "None", "undefined", " N/A "])
def test_mirror_inhaltslose_zeile_wird_keine_karte(text):
    # Stop-Hook mit leerer Variable: "null", "{}", "''" usw. dürfen keine leere Karte anlegen
    for section in ("open", "doing", "done"):
        r = ks.mirror(ACC, DEV2, section, text)
        assert r["result"] == "blank" and r["reason"] in (ks.SKIP_EMPTY, ks.SKIP_PLACEHOLDER)   # Grund sichtbar
    assert ks.list_cards(ACC, OWNER, "all") == []
    assert ks.known_agents(ACC)[0]["key"] == "dev-2"        # Lebenszeichen zählt trotzdem


@pytest.mark.parametrize("text", ["Nullrunde für Kosten prüfen.", "Keine Fehler mehr: 404", "42", "C++"])
def test_mirror_kurze_echte_zeile_bleibt_karte(text):        # Positivkontrolle
    assert ks.mirror(ACC, DEV2, "open", text)["result"] == "created"


def test_mirror_gleiche_done_zeile_schliesst_nicht_jede_neue_karte():
    # Call cobalt-keen-ember 06.11.: Timo ändert bei jedem Status die doing-Zeile, die done-Zeile (ein Beleg)
    # bleibt gleich. Vorher: jede doing-Zeile neue Karte, dieselbe done-Zeile beendete sie sofort (Regel 4),
    # Delta las "übernommen ... fertig" mit hochzählenden Nummern (658, 661, 664 ...) vor.
    done = "Brave-Key im Keystore hinterlegt, Beleg: Suche liefert Treffer."
    nrs = []
    for i, doing in enumerate(["Power-Knopf: Wortlaut prüfen.", "Neue Karte anlegen für Testlauf am Abend.",
                               "Logs vom Morgen durchsehen und zusammenfassen."]):
        rd = ks.mirror(ACC, DEV2, "doing", doing, now=100.0 + i)
        ks.mirror(ACC, DEV2, "done", done, now=100.5 + i)
        nrs.append(rd.get("nr"))
    cards = ks.list_cards(ACC, OWNER, "all")
    beendet = [c for c in cards if c["state"] == "beendet"]
    assert len(beendet) == 1                       # die Zeile wirkt genau einmal
    assert len(cards) == 2                         # danach bleibt die doing-Karte stehen (Regel 4), keine neue je Status
    again = ks.mirror(ACC, DEV2, "done", done, now=200.0)
    assert again["result"] == "same"


def test_mirror_neue_done_zeile_beendet_weiter():   # Positivkontrolle: eine NEUE done-Zeile wirkt wie bisher
    ks.mirror(ACC, DEV2, "done", "Erster Beleg: Test grün.", now=1.0)
    r = ks.mirror(ACC, DEV2, "doing", "Handymenü: Abstand angleichen.", now=2.0)
    d = ks.mirror(ACC, DEV2, "done", "Handymenü: Abstand angeglichen, live.", now=3.0)
    assert d["result"] == "done" and d["nr"] == r["nr"]


@pytest.mark.parametrize("text", ["--context", "--faq", '--context "Stand"', "Frage::Antwort",
                                  "Braucht es 852?::Für Deltas eigene Formulierung ja",
                                  "Wann ist der Fix live? :: nach dem Call"])
def test_mirror_status_argument_bruchstueck_wird_keine_karte(text):
    # 09.11.: Flags an vh-helper wurden offene Punkte und damit Karten
    for section in ("open", "doing", "done"):
        assert ks.mirror(ACC, DEV2, section, text) == {"result": "blank", "reason": ks.SKIP_ARG}
    assert ks.list_cards(ACC, OWNER, "all") == []


@pytest.mark.parametrize("text", ["C++ std::vector im Parser fixen", "Ratio 2::1 prüfen",
                                  "Warum hängt der Join? Ursache finden", "Login-Knopf -- neu bauen"])
def test_mirror_echte_zeile_mit_doppelpunkt_bleibt_karte(text):      # Positivkontrolle
    assert ks.mirror(ACC, DEV2, "open", text)["result"] == "created"
