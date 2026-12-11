"""Kanban-Ansage ohne Ersatzsatz (Produktentscheidung 10.11.2026, live 72fd29cf, Call drift-flux-nova-W9NN 22:58 UTC):
kanban_delta meldete "Ilka: eine Sache übernommen, arbeitet daran (Board-Ansicht)", Delta sagte richtig
"Ilka arbeitet an der Board-Ansicht.", claimcheck fand keinen Beleg (add_board zählt nur doing/done) und
ersetzte den Satz durch "Einen Stand von Ilka habe ich noch nicht." AGT-R36: ein Filter ersetzt nie still
richtige Ausgabe. Fix: (a) Fakten des Häppchens werden je Gruppe Beleg wie der Board-Weg (übernommen = Stand,
nur abgeschlossen = fertig), (b) nur in Kanban-Häppchen-Turns kein Stand-Ersatz; alle anderen Arten wie bisher."""

from __future__ import annotations

import asyncio

import pytest

from agent import kanban_delta, relay, v5mode
from agent.claimcheck import EvidenceLog, check
from agent.outfilter import SpeechFilter
from agent.statustakt import say_instruction
from agent.tests.test_multi_operator import CL, _build
from agent.tests.test_status_takt import _llm_turn

SAID = "Ilka arbeitet an der Board-Ansicht."
P = ["Ilka", "Milan"]
G_ILKA = {"kind": "picked", "who": "Ilka", "ids": ["e1"], "titles": ["Board-Ansicht"], "proofs": [], "etas": [],
          "at": 0}
G_MILAN = {"kind": "done", "who": "Milan", "ids": ["e2"], "titles": ["Testwand"], "proofs": [], "etas": [], "at": 0}


def _filter(log: EvidenceLog, *, keep: bool) -> SpeechFilter:
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        solo=lambda: False, claims=lambda s: check(s, log, people=P), keep_stand=keep)


def _say(f: SpeechFilter, s: str) -> str:
    return (f.feed(s + " ") + f.flush()).strip()


def _log(*groups: dict) -> EvidenceLog:
    log = EvidenceLog()
    for who, line, done in kanban_delta.chunk_evidence(list(groups), False):
        log.add(who, line, done=done, stand_only=not done)
    return log


# ----- (b) kein Stand-Ersatz im Häppchen-Turn, sonst alles wie bisher --------------------------------

def test_repro_ansage_wird_unveraendert_gesprochen():
    f = _filter(EvidenceLog(), keep=True)
    assert _say(f, SAID) == SAID and not f.dropped


@pytest.mark.parametrize("said", [
    "Milan hat die Testwand fertig deployt.", "Das ist korrigiert.", "Ich habe das an Ilka weitergegeben.",
    "Ilka ist fertig mit der Board-Ansicht.", "Ilka hat die Board-Ansicht abgeschlossen.",
])
def test_andere_arten_auch_im_haeppchen_wie_bisher(said):
    out = _say(_filter(EvidenceLog(), keep=True), said)
    assert out != said and out == _say(_filter(EvidenceLog(), keep=False), said)


def test_positivkontrolle_nutzerantwort_wie_bisher():
    # Karte #9 A (Produktentscheidung 11.11.): unbelegte Arbeitsbehauptung fällt weg, kein Ersatzsatz „Einen Stand von …“ mehr
    assert _say(_filter(EvidenceLog(), keep=False), SAID) == ""
    assert _say(_filter(EvidenceLog(), keep=False), "Das ist korrigiert.") == "Dafür habe ich noch keine Bestätigung."


# ----- (a) Häppchen-Belege je Gruppe, nie stärker als der Board-Weg --------------------------------

def test_haeppchen_belegt_deltas_fassung():
    assert check(SAID, EvidenceLog(), people=P)[1] == "unbacked"     # ohne Häppchen: kein Beleg
    assert check(SAID, _log(G_ILKA), people=P) == (SAID, "ok")


@pytest.mark.parametrize("said", ["Ilka ist fertig mit der Board-Ansicht.", "Ilka hat die Board-Ansicht abgeschlossen.",
                                  "Die Board-Ansicht ist fertig."])
def test_uebernommen_belegt_nie_fertig(said):
    assert check(said, _log(G_ILKA), people=P)[1] not in ("ok", "sourced")   # auch kein "Laut Ilka"


def test_activity_zeile_belegt_weiter_wie_bisher():
    log = _log(G_ILKA)
    log.add("Ilka", "Board-Ansicht abgeschlossen")                   # echte Meldung von Ilka
    assert check("Ilka hat die Board-Ansicht abgeschlossen.", log, people=P)[1] == "ok"


def test_gemischte_gruppen_belegen_nie_den_anderen_agenten():
    log = _log(G_ILKA, G_MILAN)
    assert check("Ilka ist fertig mit der Testwand.", log, people=P)[1] != "ok"
    assert check("Milan arbeitet an der Board-Ansicht.", log, people=P)[1] != "ok"
    assert check("Milan ist fertig mit der Testwand.", log, people=P)[1] in ("ok", "sourced")   # echter Beleg


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    yield
    v5mode.set_active(False)


async def test_kanban_ansage_registriert_belege_je_gruppe(hub, monkeypatch):
    v5mode.set_active(True)
    session, agent, room, h = _build()
    await h.on_agent_presence(True, "Claude", None, operators=[CL])
    replies: list[str] = []
    session.generate_reply = lambda instructions="", allow_interruptions=True, **k: replies.append(instructions)
    monkeypatch.setattr(relay, "takt_quiet_s", lambda: 0.0)
    instr = kanban_delta.chunk_instruction([G_ILKA, G_MILAN], False)
    assert agent.hub_announce("kanban e1,e2", kanban_delta.chunk_text([G_ILKA, G_MILAN], False), None,
                              instruction=instr, evidence=kanban_delta.chunk_evidence([G_ILKA, G_MILAN], False))
    for _ in range(10):
        h.status_takt_tick()
        await asyncio.sleep(0.02)
    assert instr in replies
    log = agent.claim_evidence
    assert check(SAID, log, people=P) == (SAID, "ok")
    assert check("Ilka ist fertig mit der Testwand.", log, people=P)[1] != "ok"
    assert check("Ilka ist fertig mit der Board-Ansicht.", log, people=P)[1] != "ok"


# ----- Durchreichung im echten llm_node -------------------------------------------------------------

async def test_llm_node_haeppchen_spricht_satz_unveraendert(monkeypatch):
    _session, agent, _room, _h = _build()
    instr = kanban_delta.chunk_instruction([G_ILKA], False)
    text, _ctx = await _llm_turn(monkeypatch, agent, [("system", "Kern"), ("system", instr)], SAID + " ")
    assert text.strip() == SAID


async def test_llm_node_anderer_takt_turn_ersetzt_wie_bisher(monkeypatch):
    _session, agent, _room, _h = _build()
    instr = say_instruction("doing", "baut die Board-Ansicht", "Claude")
    text, _ctx = await _llm_turn(monkeypatch, agent, [("system", "Kern"), ("system", instr)], SAID + " ")
    assert "Einen Stand von" not in text and SAID not in text   # Karte #9 A: weg, kein Ersatzsatz



def test_teilsatz_verworfen_wird_geloggt(caplog):
    # claimcheck.check liefert "partial" (test_claimcheck.test_gemischter_satz_nur_die_tat_faellt_weg);
    # der Ausgabefilter verwirft den Teilsatz nie still (AGT-R36), Log ohne Inhalt
    s = "Ilka prüft die Board-Ansicht, Milan macht das Deployment."
    kept = "Ilka prüft die Board-Ansicht."
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     solo=lambda: False, claims=lambda x: (kept + " ", "partial"))
    with caplog.at_level("INFO", logger="voicehook.outfilter"):
        out = _say(f, s)
    assert out == kept
    lines = [r.getMessage() for r in caplog.records if "teilsatz verworfen" in r.getMessage()]
    assert lines == [f"[claimcheck] teilsatz verworfen art=partial len={len(s)}"]
    assert "Milan" not in lines[0] and "Ilka" not in lines[0]               # kein Inhalt im Log
