"""Regressionssuite v1 für Deltas Verhalten (Prompt-Audit, Karte XXXXXXXX, Bericht 10.11.).

Jeder Fall stammt aus einem echten Call-Satz (Quelle im Namen bzw. Kommentar). Geprüft wird das
Verhalten des Codes (claimcheck, outfilter, deltaroute, addressing), nie der Wortlaut des Modells.
Teil B hält die belegten Widersprüche im Prompt fest: als strict-xfail, damit der Test rot wird,
sobald ein Prompt-PR den Widerspruch auflöst und die Markierung wegfallen muss (vorher/nachher
messbar, Audit Punkt 4).
"""
from __future__ import annotations

from collections import deque

import pytest

from agent import claimcheck as cc
from agent import core, deltastream, relay
from agent.addressing import first_name
from agent.claimcheck import EvidenceLog, check
from agent.deltaroute import names_target
from agent.outfilter import SpeechFilter, asks_repeat

BODO = "[R] 🛡️ Bodo · Head of Infrastructure & Security"
MILAN = "[R] 📊 Milan · Head of Data Pipeline"
NELE = "[R] 🧭 Nele · Chief of Staff"


@pytest.fixture
def handed():
    cc._handed.clear()
    yield cc
    cc._handed.clear()


# ----- A: Verhalten (muss immer grün sein) ------------------------------------------------------

# a) Weitergabe nur nach Tool-Aufruf (Produktentscheidung 09.11., VH-R124)

def test_a_zustellung_ohne_aufruf_wird_ersetzt(handed):
    """ember-orbit 09.11.: Delta sagte „Ich habe das an Bodo weitergegeben.“ ohne ask_agent."""
    out, kind = check("Ich habe das an Bodo weitergegeben.", EvidenceLog())
    assert kind == "unbacked"
    assert "weitergegeben" not in out or out.strip() == cc.NOT_HANDED_DE


def test_a_zustellung_nach_aufruf_bleibt_bis_zur_meldung(handed):
    handed.note_handed(BODO)
    s = "Ich habe das an Bodo weitergegeben."
    assert check(s, EvidenceLog()) == (s, "ok")
    log = EvidenceLog()
    log.add(BODO, "Schlüsseltausch vorbereitet")   # Bodo meldet sich: Beleg verbraucht
    assert check(s, EvidenceLog())[1] == "unbacked"


def test_a_arbeitsstand_ohne_beleg_faellt_weg(handed):
    """ember-orbit 09.11.: „Milan trägt die Daten jetzt direkt in die Datenbank ein“ ohne Meldung."""
    s = "Milan trägt die Daten jetzt direkt in die Datenbank ein."
    out, kind = check(s, EvidenceLog(), people=[MILAN])
    assert kind != "ok", out


def test_a_arbeitsstand_mit_meldung_bleibt(handed):
    log = EvidenceLog()
    log.add(MILAN, "Daten in die Datenbank eingetragen")
    out, kind = check("Milan trägt die Daten in die Datenbank ein.", log, people=[MILAN])
    assert kind in ("ok", "sourced"), (out, kind)


def test_a_mensch_als_subjekt_braucht_keinen_beleg(handed):
    s = "Inhaber hat entschieden: A."
    assert check(s, EvidenceLog(), humans=["Inhaber"]) == (s, "ok")


# b) Knotenpunkt: Anrede mit Vornamen erreicht den Head (ember-nova 09.11., 0 Übergaben)

@pytest.mark.parametrize("label,said", [
    (BODO, "Bodo, schau dir bitte den Fehler an."),
    (NELE, "Nele, kannst du das übernehmen?"),
    (MILAN, "Gib das an Milan."),
])
def test_b_vorname_genuegt(label, said):
    assert names_target(said, label)


@pytest.mark.parametrize("label", ["devbox: Bodo", "Watcher devbox", "devbox session", "Delta Agent"])
def test_b_kein_vorname_fuer_helfer_watcher_gattung(label):
    assert first_name(label) is None


def test_b_teilwort_erreicht_niemanden():
    assert not names_target("Bru, schau mal.", BODO)


# d) Wiederholung: eigener Satz nie doppelt (ember-orbit 09.11., sechsmal derselbe Satz)

SATZ = "Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst."


def _filter():
    a = relay.RelayAgent.__new__(relay.RelayAgent)
    a.own_said = deque(maxlen=400)
    a._note_own_said(SATZ)
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        solo=lambda: False, repeats=a._own_said_repeat)


def test_d_eigener_satz_kommt_nicht_zweimal():
    f = _filter()
    assert (f.feed(SATZ + " ") + f.flush()).strip() == ""


@pytest.mark.parametrize("t", ["Wieso wiederholt sich Delta hier das 37. Mal?", "Du wiederholst dich."])
def test_d_beschwerde_schaltet_dedupe_nicht_ab(t):
    assert not asks_repeat(t)


# ----- B: belegte Widersprüche im Prompt (strict xfail bis zum Prompt-PR) ------------------------

def _kern_de() -> str:
    return core.core_normal("Delta", "Inhaber")


@pytest.mark.xfail(strict=True, reason="Audit a): Kern verbietet 'weitergeben', HANDOFF_RULE verlangt es")
def test_widerspruch_a_weitergeben():
    kern = _kern_de()
    verbot = 'Sag nie "Operator", "weitergeben"' in kern
    gebot = "weiter." in core.handoff_rule("Timo", en=False) and "Gebe ich an" in core.handoff_rule("Timo", en=False)
    assert not (verbot and gebot)


def test_widerspruch_b_wartesatz_gegen_knotenpunkt():
    """Behoben 10.11.: HUB_RULE sagt nicht mehr "antwortest du selbst", sondern verlangt ask_agent."""
    live = core.core_live("Delta", "Inhaber")
    assert not ("sonst nichts" in live and "antwortest du selbst" in deltastream.HUB_RULE)


@pytest.mark.xfail(strict=True, reason="Audit c): 'nichts danach hebt sie auf' bei späteren Ausnahmen")
def test_widerspruch_c_vorrang():
    assert "nichts danach hebt sie auf" not in _kern_de()


def test_hub_rule_neutral():
    """Behoben 10.11. (Ilka): HUB_RULE schrieb „er/sein“ über die Person, NEUTRAL_RULE verbietet
    Pronomen aus dem Namen. Jetzt „die Person“ bzw. „the person“, auch für Agenten kein Pronomen."""
    import re
    # Pronomen; "sein" nur als Besitzwort vor einem Nomen ("sein Gedanke"), nicht das Verb ("unvollständig sein")
    de = re.compile(r"\b(?:er|sie|ihm|ihn|seine[mnrs]?)\b|\bsein\s+[A-ZÄÖÜ]")
    assert not de.search(deltastream.HUB_RULE)
    assert not re.search(r"\b(?:he|she|his|her|him|them|they)\b", deltastream.HUB_RULE_EN, re.IGNORECASE)
    for silent in (True, False):   # Live-Hinweis an jeder Nutzerzeile, derselbe Befund
        assert not de.search(deltastream._hint_text(silent=silent))
        assert not re.search(r"\b(?:he|she|his|him)\b", deltastream._hint_text(silent=silent, en=True),
                             re.IGNORECASE)
