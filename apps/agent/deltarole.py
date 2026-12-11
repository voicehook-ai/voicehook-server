"""Deltas Rolle als Code-Pflicht, nicht als Prompt-Hoffnung (Produktentscheidung 29.10.2026, Root Cause).

Vorfall flux-onyx-bold-FEUA 12:29:31: 12 Entscheidungen offen, Delta sagte "Ich höre dich, gerade
gibt es nichts Neues." Der Satz kam nicht vom Modell, sondern aus dem Code: relay._delta_fallback
(DELTA_HEARD) feuerte über _delta_silent_check 1,5 s nach thinking -> listening, während der
Delta-Strom (deltastream.py) den nächsten Aufruf noch rechnete (Antwort kam 12:29:32). Der
Ersatzsatz kannte nur das Board ("doing"), nie die offenen Karten. Dazu sagte die Kernregel
"steht dort nichts: nichts Neues", obwohl schon angesagte Karten dort nur noch als Wissen stehen.

Pflicht (Code entscheidet, das Modell formuliert nur):
  * open_stand_line: Stand-Satz aus den offenen Entscheidungen (Anzahl + erste mit Inhalt).
    Jeder Ersatz- oder "nichts Neues"-Satz geht hier durch; "nichts Neues" nur bei 0 offenen.
  * says_nothing_new: erkennt "nichts Neues"/"nothing new" in Deltas eigener Ausgabe; der
    Sprachfilter (outfilter.SpeechFilter, stand_line) ersetzt den Satz dann durch open_stand_line.
"Gelesen" (solo.ReadOnce) dämpft nur das erneute Vorlesen, entfernt eine offene Karte aber nie
aus diesem Satz: gezählt werden alle Karten mit state "open".
"""

from __future__ import annotations

import re

STAND_Q_MAX = 140   # Frage der ersten Karte im Satz, gekürzt am Wortende

_NOTHING_NEW = re.compile(
    r"\b(?:nichts\s+neues|nichts\s+neu(?:es)?\s+(?:da|gibt)|gibt\s+(?:es\s+)?nichts\s+neues|"
    r"keine\s+neuigkeiten|nothing\s+new|no\s+news|no\s+updates?)\b",
    re.IGNORECASE)


def says_nothing_new(text: str | None) -> bool:
    return bool(text and _NOTHING_NEW.search(text))


def _open(items: list) -> list:
    """Offene Karten aufsteigend nach Nummer; decisions.Item oder Tupel (id, Nummer, Frage, ...)."""
    out = []
    for it in items or []:
        if isinstance(it, tuple):
            if len(it) > 2 and it[1] is not None:
                out.append((it[1], str(it[2] or ""), None, bool(len(it) > 4 and it[4])))
            continue
        if getattr(it, "state", "open") != "open" or getattr(it, "number", None) is None:
            continue
        who = getattr(it, "who", None)
        try:
            who = who() if callable(who) else (getattr(it, "agent", None) or None)
        except Exception:  # noqa: BLE001
            who = None
        orphan = getattr(it, "orphan_since", None) is not None
        out.append((it.number, str(getattr(it, "question", "") or ""), who, orphan))
    return sorted(out, key=lambda x: x[0])


def _tup(it):   # einheitlich auf (num, frage, who, orphan)
    return it if len(it) == 4 else (it[0], it[1], it[2], False)


def open_count(items: list) -> int:
    return len(_open(items))


def orphan_count(items: list) -> int:
    return sum(1 for t in _open(items) if t[3])


def _clip(text: str, limit: int) -> str:
    t = " ".join(text.split()).rstrip("?.! ")
    if len(t) <= limit:
        return t
    return t[:limit].rsplit(" ", 1)[0] + " …"


def open_stand_line(items: list, *, en: bool = False) -> str | None:
    """Stand-Satz aus den offenen Entscheidungen, None ohne offene. Höchstens zwei Zahlen je Satz
    (numlist: keine Zahlenlisten sprechen): Anzahl, dann die erste Karte mit Nummer und Inhalt."""
    all_open = _open(items)
    if not all_open:
        return None
    owned = [t for t in all_open if not t[3]]
    orph = len(all_open) - len(owned)
    opn = owned or all_open   # nur verwaiste da: die erste trotzdem nennen
    n = len(opn)
    num, q, who = opn[0][0], opn[0][1], opn[0][2]
    frm = (f" from {who}" if en else f" von {who}") if who else ""
    q = _clip(q, STAND_Q_MAX)
    if en:
        head = ("One decision is open on the board." if n == 1 else
                f"{n} decisions are open on the board.")
        first = (f"It is number {num}{frm}: {q}?" if n == 1 else f"The first is number {num}{frm}: {q}?")
        tail = "" if n == 1 else " Shall I read them out one by one?"
        orph = f" Plus {orph} orphaned cards whose creator has left the call." if orph else ""
        return f"{head} {first}{tail}{orph}"
    head = ("Auf dem Board ist eine Entscheidung offen." if n == 1 else
            f"Auf dem Board sind {n} Entscheidungen offen.")
    first = (f"Es ist Nummer {num}{frm}: {q}?" if n == 1 else f"Die erste ist Nummer {num}{frm}: {q}?")
    tail = "" if n == 1 else " Soll ich sie der Reihe nach vorlesen?"
    orph_s = f" Dazu {orph} verwaiste Karten, deren Ersteller den Call verlassen hat." if orph else ""
    return f"{head} {first}{tail}{orph_s}"
