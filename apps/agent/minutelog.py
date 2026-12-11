"""Minutenzeile je Raum (Team 07.12.2026): reine Metadaten. Kein Inhalt, keine Verhaltensänderung,
kein Filter.

Zweck: sehen, wie Calls verlaufen (Finals, Delta-Antworten, Schweigen je Minute). Messung 07.12. aus den
Box-Logs (5 Calls): In Gesprächen mit Delta kamen 0,20 bis 0,47 Delta-Antworten je Final; in einer Strecke,
in der der Mensch den Call nur mitschreiben ließ (Raum nova-solar-solar-WWC9, 6 auf 807 Finals), 0,007.

Korrektur 07.12.: Diese Strecke galt zunächst als ungewolltes Nebengespräch und als Anlass für eine
Automatik, die das Mikro stumm schaltet. Sie war Absicht (Inhaber: "das war absicht"). Eine solche Automatik
ist damit NICHT geplant; ohne ausdrücklichen Auftrag wird aus diesen Zahlen keine Schwelle abgeleitet.

Eine Zeile je Minute, nur wenn in der Minute etwas geschah:
  [minute] finals=N finals_ton_aus=N delta_antworten=N schweigen=N sonst=N agent=ja|nein
`finals_ton_aus`: Finals, während der Mensch den Ton aus hatte (relay.on_human_state). Nie Text, nie Namen.
"""
from __future__ import annotations

import logging

log = logging.getLogger("voicehook.minutelog")

PERIOD_S = 60.0
ANTWORT_FLAGS = frozenset({"antwort", "kurz"})   # Delta spricht selbst (deltastream.ANTWORT/KURZ)
SCHWEIGEN_FLAG = "schweigen"


class MinuteLog:
    """Zähler einer Minute; flush() schreibt die Zeile und setzt zurück."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self.finals = 0
        self.finals_ton_aus = 0
        self.antworten = 0
        self.schweigen = 0
        self.sonst = 0

    def final(self, *, ton_aus: bool = False) -> None:
        self.finals += 1
        if ton_aus:
            self.finals_ton_aus += 1

    def flag(self, flag: str) -> None:
        """Delta-Entscheidung (deltastream.decided/skip)."""
        if flag in ANTWORT_FLAGS:
            self.antworten += 1
        elif flag == SCHWEIGEN_FLAG:
            self.schweigen += 1
        else:
            self.sonst += 1

    def flush(self, *, agent: bool) -> dict | None:
        """Zeile für die abgelaufene Minute; None, wenn nichts geschah (keine Leerzeilen)."""
        row = {"finals": self.finals, "finals_ton_aus": self.finals_ton_aus,
               "delta_antworten": self.antworten, "schweigen": self.schweigen, "sonst": self.sonst}
        self._reset()
        if not any(row.values()):
            return None
        log.info("[minute] finals=%d finals_ton_aus=%d delta_antworten=%d schweigen=%d sonst=%d agent=%s",
                 row["finals"], row["finals_ton_aus"], row["delta_antworten"], row["schweigen"],
                 row["sonst"], "ja" if agent else "nein")
        return {**row, "agent": agent}
