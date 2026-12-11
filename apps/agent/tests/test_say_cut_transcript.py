"""Say mitten im Satz abgebrochen, Mitschrift zeigte den vollen Text (Produktentscheidung 20.10.2026,
Raum keen-flux-orbit-T5MM, Normal-Modus, ca. 08:29 bis 08:37 UTC).

Prod-Log: seq 1, 2, 6 und 7 endeten mit `interrupted reason=barge_in`. Jedes Mal lief die
Nutzer-VAD 2,7 bis 8,7 s am Stück, auch während livekit die Ausgabe schon pausiert hatte
(kein Agenten-Audio, also kein eigenes Echo), und Deepgram lieferte 46 bis 271 Zeichen als
Nutzer-Turn. Den Inhalt loggen wir nicht, also bleibt offen, wer da sprach. Darum:

(1) Diagnose statt Raten: bei jedem Abbruch eine Logzeile mit der Kategorie und nur Zahlen
    (bestätigte Wörter, Echo der eigenen say, Echo kurz davor gespielter says, Abstand zum
    Sprechbeginn, Hauptsprecher fest), nie Inhalte.
(2) Mitschrift: Final von livekit trägt `interrupted`, eine Zwischenfassung ohne Final wird
    nicht als voller Text abgeschlossen, und eine von livekit pausierte Operator-Ausgabe
    meldet pause/resume, damit die Seite nicht weiter aufdeckt.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from agent.tests.test_agent_transcript_interim import _live
from agent.tests.test_say_queue import LONG, QUIET, _build, _pkt


def _tr(text: str, final: bool = True) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, speaker_id=None)


# ── (1) Diagnose: Kategorie und Zahlen, nie Inhalte ──────────────────────────────────
def test_barge_diag_counts_categories() -> None:
    from agent.relay import barge_diag

    say = "Der Fix ist gebaut und getestet."
    prev = "Die Anreicherung läuft in Stufen bis zur Mailadresse."
    heard = [
        (10.0, "alt alt alt", True),                 # vor Beginn: zählt nicht
        (11.0, "der fix ist gebaut", True),          # Echo der laufenden say
        (11.5, "anreicherung in stufen", True),      # Echo der vorigen say
        (12.2, "Moment warte mal kurz", True),       # eigene Wörter
    ]
    d = barge_diag(heard, 10.5, say, [prev])
    assert d == {"woerter": 7, "gehoert": 3, "echo_eigen": 1, "echo_vorher": 1, "erstes_nach_s": 0.5}


def test_barge_diag_empty() -> None:
    from agent.relay import barge_diag

    assert barge_diag([], 1.0, "x", []) == {"woerter": 0, "gehoert": 0, "echo_eigen": 0,
                                            "echo_vorher": 0, "erstes_nach_s": None}


@pytest.mark.asyncio
async def test_real_barge_logs_category_without_content(caplog) -> None:
    """Positivkontrolle: echte Nutzersprache bricht weiter ab (barge_in, Endzustand) und die
    Logzeile nennt nur Kategorie und Zahlen."""
    caplog.set_level(logging.INFO, logger="voicehook.relay")
    session, _agent, _room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    h.on_user_transcript(_tr("Moment warte mal kurz"))
    session.handles[0].finish("Der Fix ist gebaut", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1                       # kein Nachsprechen (wie #487)
    lines = [r.getMessage() for r in caplog.records if "[say-cut]" in r.getMessage()]
    assert len(lines) == 1, lines
    line = lines[0]
    assert "grund=barge_in" in line and "woerter=4" in line and "echo_vorher=0" in line
    assert "gesprochen=18/" in line
    assert "Moment" not in line and "warte" not in line and "Fix" not in line


@pytest.mark.asyncio
async def test_echo_of_previous_say_is_logged_as_category(caplog) -> None:
    """Echo der kurz davor gespielten say (Final kommt verspätet in der nächsten an): die
    Diagnose zählt es als echo_vorher. Verhalten unverändert (nicht belegt, nur gemessen)."""
    caplog.set_level(logging.INFO, logger="voicehook.relay")
    session, _agent, _room, h = _build(live=False)
    prev = "Die Anreicherung läuft in Stufen bis zur Mailadresse."
    await h.on_say(_pkt({"text": prev, "seq": 1}))
    session.handles[0].finish()
    await asyncio.sleep(QUIET * 3)
    await h.on_say(_pkt({"text": LONG, "seq": 2}))
    await asyncio.sleep(QUIET)
    h.on_user_transcript(_tr("die anreicherung läuft in stufen"))
    session.handles[1].finish("Der Fix", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    line = next(r.getMessage() for r in caplog.records if "[say-cut]" in r.getMessage())
    assert "seq=2" in line and "echo_vorher=1" in line and "echo_eigen=0" in line


@pytest.mark.asyncio
async def test_noise_cut_logs_no_user_speech(caplog) -> None:
    caplog.set_level(logging.INFO, logger="voicehook.relay")
    session, _agent, _room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.handles[0].finish("Der Fix", interrupted=True)   # kein Transkript
    await asyncio.sleep(QUIET * 3)
    line = next(r.getMessage() for r in caplog.records if "[say-cut]" in r.getMessage())
    assert "grund=no_user_speech" in line and "woerter=0" in line and "erstes_nach=-" in line
    assert len(session.said) == 2                              # Rest läuft weiter


# ── (2) Mitschrift endet an der Abbruchstelle ────────────────────────────────────────
def test_done_after_interrupt_does_not_publish_full_interim() -> None:
    """Repro: livekit hatte nach dem Abbruch kein gesprochenes Stück (kein Final), der Worker
    schloss die Zeile mit dem ganzen vorauslaufenden LLM-Text als final ab."""
    al, _seg, sent, _later = _live()
    al.chunk("s", "Ich schau mir den Build an und melde mich gleich wieder.", speaking=True)
    al.done("s", interrupted=True)
    assert [m["final"] for m in sent] == [False, True]
    assert sent[1]["id"] == sent[0]["id"]
    assert sent[1]["text"] == "" and sent[1]["interrupted"] is True


def test_done_without_interrupt_keeps_shown_text() -> None:
    """Positivkontrolle: ohne Abbruch bleibt das Verhalten (Zeile mit dem Gezeigten zu)."""
    al, _seg, sent, _later = _live()
    al.chunk("s", "Ich schau ", speaking=True)
    al.done("s")
    assert sent[1]["text"] == "Ich schau" and "interrupted" not in sent[1]


def test_final_flags_carry_interrupted() -> None:
    from agent.worker import transcript_final_flags

    assert transcript_final_flags(SimpleNamespace(interrupted=True)) == {"interrupted": True}
    assert transcript_final_flags(SimpleNamespace(interrupted=False)) == {}
    assert transcript_final_flags(SimpleNamespace()) == {}


def test_operator_live_phase_pause_resume() -> None:
    """livekit pausiert die Ausgabe (false interruption, Handle offen): pause, beim
    Weitersprechen resume, je einmal; fremde/abgeschlossene ids nichts."""
    from agent.worker import operator_live_phase

    live_sent, paused = {"h1"}, set()
    assert operator_live_phase("listening", "h1", live_sent, paused) == "pause"
    assert operator_live_phase("listening", "h1", live_sent, paused) is None   # nur einmal
    assert operator_live_phase("speaking", "h1", live_sent, paused) == "resume"
    assert operator_live_phase("speaking", "h1", live_sent, paused) is None
    assert operator_live_phase("listening", "h2", live_sent, paused) is None   # nicht live
    assert operator_live_phase("listening", "", live_sent, paused) is None
