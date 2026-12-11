"""Unscharfes Namens-Matching für Deltas Weitergabe (Live 10.11., rapid-calm-cobalt-F2XS: „frag den per
Delta-Kanal bei Milam an“, gemeint war Milan; Karte XXXXXXXX Teil 2). Nie raten: nur genau ein Treffer."""
from __future__ import annotations

import pytest

from agent import deltaroute

AGENTS = {
    "milan-1": "[R] Milan · Head of Data Pipeline",
    "bodo-1": "[R] 🛡️ Bodo · Head of Infrastructure & Security",
    "nele-1": "[R] 🧭 Nele · Chief of Staff",
    "timo-1": "[L] 💻 Timo · Laptop-Agent",
    "kolja-1": "[R] 🎨 Kolja · Head of Frontend",
}


@pytest.mark.parametrize("word,ident", [("Milam", "milan-1"), ("Millan", "milan-1"), ("Boddo", "bodo-1"),
                                        ("Boda", "bodo-1"), ("Tima", "timo-1")])
def test_falsch_erkannter_vorname(word, ident):
    assert deltaroute.fuzzy_first_name(word, AGENTS) == ident


@pytest.mark.parametrize("word", ["Daten", "kann", "Mails", "Thema", "Bitte", "Mal", "Nordsee"])
def test_normale_woerter_treffen_niemanden(word):
    assert deltaroute.fuzzy_first_name(word, AGENTS) is None


def test_mehrdeutig_rät_nie():
    two = {"a": "Milan · Daten", "b": "Milas · Vertrieb"}
    assert deltaroute.fuzzy_first_name("Milam", two) is None


def test_ask_agent_ziel_milam_geht_an_milan():
    assert deltaroute.pick_target("Milam", AGENTS, []) == ("milan-1", None)
    # ohne Ziel, aber der Name steckt (falsch erkannt) in der Frage
    assert deltaroute.pick_target(None, AGENTS, [], question="Okay, dann frag den per Delta Kanal bei Milam an.") \
        == ("milan-1", None)
