"""Aktivitäten ohne Aussage (Produktentscheidung 26.10.2026): nie vorlesen, nie als Neuigkeit an Delta.
Repro: Router-Activity "Bash: Call mithören" wurde als "ich höre im Call mit" vorgelesen."""

from __future__ import annotations

import pytest

from agent.activity import NOISE_RULE_DE, NOISE_RULE_EN, is_noise_activity, speakable_lines
from agent.awareness import snapshot_rules
from agent.humanstate import ReturnLog

NOISE = ["Bash: Call mithören", "12:00:01 Bash: Call mithören", "Bash", "Bash: relay-next", "listen", "next",
         "Bash: voicehook-agent listen --idle-timeout 0", "Rückmeldungen überwachen", "Listener neu gestartet",
         "Board aktualisiert", "Bash: Board setzen", "Bash: voicehook-agent status", "Warte auf nächstes Ereignis",
         "Read", "Ich höre im Call mit", "Bash: sleep 5", "Listener-Neustart"]
CONTENT = ["Baue Filter für Aktivitäten", "Tests grün für PR 698", "12:00 Bash: Tests grün für PR 698",
           "PR 458 gemergt", "Wartet auf deine Freigabe für den Deploy", "Baue den Listener-Wrapper neu"]


@pytest.mark.parametrize("t", NOISE)
def test_noise_erkannt(t):  # noqa: ANN001
    assert is_noise_activity(t), t
    assert speakable_lines([t]) is None


@pytest.mark.parametrize("t", CONTENT)
def test_inhalt_bleibt(t):  # noqa: ANN001
    assert not is_noise_activity(t), t
    assert speakable_lines([t]), t


def test_feed_gemischt():
    out = speakable_lines(["12:00:00 Bash: Call mithören", "12:00:05 Bash: Tests grün für PR 698"])
    assert out == ["12:00:05 Tests grün für PR 698"]


def test_returnlog_nimmt_noise_nicht():
    log = ReturnLog(lambda: 0.0)
    log.start()
    log.note("done", "Call mithören")
    log.note("done", "Tests grün für PR 698")
    assert [i.text for i in log.items] == ["Tests grün für PR 698"]


def test_takt_kein_neues_bei_noise():
    from agent.statustakt import StatusTakt  # noqa: PLC0415

    t = StatusTakt(clock=lambda: 0.0) if "clock" in StatusTakt.__init__.__code__.co_varnames else StatusTakt()
    t.on_activity(["12:00 Call mithören"], op="a", who="Router")
    assert t.activity is None
    t.on_activity(["12:01 Tests grün für PR 698"], op="a", who="Router")
    assert t.activity is not None


@pytest.mark.parametrize("solo", [False, True])
def test_regel_im_systemprompt(solo):  # noqa: ANN001
    assert NOISE_RULE_DE in snapshot_rules(en=False, solo=solo)
    assert NOISE_RULE_EN in snapshot_rules(en=True, solo=solo)
