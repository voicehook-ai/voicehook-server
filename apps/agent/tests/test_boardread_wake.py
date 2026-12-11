"""Weniger Delta-Wakes bei Helfer-Board-Events (Kosten-Hebel 2b, Produktentscheidung 22.10.2026).

Befund (Call orbit-prime-brisk-57DM): 94 Leerlauf-Vorlesungen, jede ein Delta-Aufruf mit ~12.000
Tokens Kontext plus TTS. Viele davon waren Helfer-Einträge, die es schon gab: umformuliert
("CI läuft" -> "CI für PR 609 läuft noch"), derselbe Stand erneut gepusht, oder mehrere Helfer
kurz nacheinander.

Neu (nur das Vorlesen im Leerlauf, nie der Kontext: alles steht weiter im Schnappschuss):
  1. Umformulierung: ein Eintrag, der einem schon gelesenen oder wartenden desselben Absenders fast
     gleicht (Wortmenge, Jaccard >= 0,7, ab 4 Wörtern), weckt Delta nicht. "erledigt" nach
     "macht gerade" bleibt neu (Fertigmeldung ist relevant).
  2./3. Helfer-Abstand (90 s) und Verfall (600 s) sind seit 23.10. abgeschafft (keine Zeitlimits).
Die eigenen Board-Einträge des Agenten im Call bleiben wie bisher. Entscheidungsrunde
(Karten nach 8 s Stille) unberührt: hier entstehen keine neuen Auslöser, nur weniger.
"""

from __future__ import annotations

import pytest

from agent import boardread as br
from agent.boardread import BoardRead


@pytest.fixture(autouse=True)
def _env(monkeypatch):  # noqa: ANN001
    for k in ("VOICEHOOK_BOARDREAD_IDLE_S",):
        monkeypatch.delenv(k, raising=False)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _b(doing=None, open_=(), done=()):  # noqa: ANN001, ANN202
    return {"doing": doing, "open": list(open_), "done": list(done)}


def _drain(r: BoardRead, c: Clock, step: float = 30.0, n: int = 50) -> list[str]:
    """Leerlauf simulieren: alle `step` Sekunden einmal pick (Ruhe seit dem letzten Vorlesen)."""
    out, quiet = [], c.t
    for _ in range(n):
        c.t += step
        e = r.pick(quiet)
        if e is not None:
            out.append(e.text)
            quiet = c.t
    return out


def test_rephrased_helper_entry_does_not_wake():
    c = Clock()
    r = BoardRead(c)
    r.note_board(_b("CI für PR 609 läuft gerade noch"), op="claude-1", who="Lumen", helper=True)
    assert [e.text for e in r.pending()] == ["CI für PR 609 läuft gerade noch"]
    r.note_board(_b("CI für PR 609 läuft noch gerade"), op="claude-1", who="Lumen", helper=True)
    r.note_board(_b("die CI für PR 609 läuft gerade noch"), op="claude-1", who="Lumen", helper=True)
    assert len(r.pending()) == 1
    # Positivkontrolle: echter neuer Inhalt desselben Helfers wartet
    r.note_board(_b("Review für PR 612 angefragt beim Inhaber"), op="claude-1", who="Lumen", helper=True)
    assert len(r.pending()) == 2


def test_rephrase_after_read_does_not_wake_again():
    c = Clock()
    r = BoardRead(c)
    r.note_board(_b("Abrechnungsmodul umgebaut und Tests ergänzt"), op="o", who="Lumen", helper=True)
    assert _drain(r, c) == ["Abrechnungsmodul umgebaut und Tests ergänzt"]
    r.note_board(_b("Abrechnungsmodul umgebaut, Tests ergänzt"), op="o", who="Lumen", helper=True)
    assert r.pending() == []


def test_other_helper_or_done_is_not_a_duplicate():
    c = Clock()
    r = BoardRead(c)
    r.note_board(_b("baut den Login-Fix für das Portal"), op="o", who="Lumen", helper=True)
    r.note_board(_b("baut den Login-Fix für das Portal neu"), op="o", who="Nova", helper=True)   # anderer Helfer
    r.note_board(_b(None, done=["baut den Login-Fix für das Portal."]), op="o", who="Lumen", helper=True)
    assert len(r.pending()) == 3


def test_short_entries_only_exact_dedupe():
    c = Clock()
    r = BoardRead(c)
    r.note_board(_b(None, open_=["Modul A testen"]), op="o", who="Lumen", helper=True)
    r.note_board(_b(None, open_=["Modul B testen"]), op="o", who="Lumen", helper=True)
    assert len(r.pending()) == 2
    r.note_board(_b(None, open_=["PR 541 nach dem Review mergen"]), op="o", who="Lumen", helper=True)
    r.note_board(_b(None, open_=["PR 542 nach dem Review mergen"]), op="o", who="Lumen", helper=True)
    assert len(r.pending()) == 4                        # andere Nummer: anderer Eintrag


def test_helper_reads_no_gap_no_expiry():
    """Seit 23.10. (Inhaber: keine Zeit-/Anzahl-Limits): kein Helfer-Abstand, kein Verfall nach
    Wartezeit; nur Dedup (Umformulierung desselben Absenders, schon gelesen)."""
    c = Clock()
    r = BoardRead(c)
    r.note_board(_b(None, open_=[f"Aufgabe Nummer {k} für den Helfer erledigen" for k in range(3)]),
                 op="o", who="Lumen", helper=True)
    quiet = c.t
    c.t += 30
    assert r.pick(quiet) is not None
    c.t += 5
    assert r.pick(quiet) is not None                    # direkt die nächste neue Info
    r.note_board(_b("alter Helferstand von vorhin"), op="o", who="Lumen2", helper=True)
    c.t += 3600
    picked = [r.pick(quiet) for _ in range(3)]
    assert any(e is not None and e.text == "alter Helferstand von vorhin" for e in picked)   # kein Verfall


def _stream(r: BoardRead, c: Clock) -> int:
    """Simulierter Arbeitstag-Ausschnitt (60 min): 4 Helfer pushen alle 2 Minuten ihr Board,
    jedes 2. Mal nur umformuliert/wiederholt, alle 6 Minuten ein neuer doing-Schritt und ein
    erledigter; Leerlauf durchgehend (pick alle 30 s). Zählt die Delta-Aufrufe (Vorlesungen)."""
    reads, quiet = 0, c.t
    for minute in range(60):
        if minute % 2 == 0:
            for h in range(4):
                step = minute // 6
                doing = f"arbeitet an Schritt {step} vom Teilprojekt {h} mit Tests"
                if (minute // 2) % 2:
                    doing = f"arbeitet am Teilprojekt {h} an Schritt {step} mit Tests"   # umformuliert
                done = [f"Schritt {s} vom Teilprojekt {h} fertig und getestet" for s in range(step)]
                r.note_board(_b(doing, done=done), op="o", who=f"H{h}", helper=True)
        for _ in range(2):
            c.t += 30
            if r.pick(quiet) is not None:
                reads += 1
                quiet = c.t
    return reads


def test_measure_wakes_old_vs_new(monkeypatch, capsys):
    monkeypatch.setattr(br, "SIMILAR", 2.0)            # alt: nur wortgleiche Dubletten
    c = Clock()
    old = _stream(BoardRead(c), c)
    monkeypatch.undo()
    c = Clock()
    new = _stream(BoardRead(c), c)
    with capsys.disabled():
        print(f"\n[messung] leerlauf-vorlesungen (delta-aufrufe) 60 min alt={old} neu={new}")
    assert new < old and new > 0                     # Dedup spart weiter; Positivkontrolle: es wird vorgelesen
