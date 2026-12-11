"""Selbstprüfung vor jeder Aussage (Inhaber, Live-Call 21.10.2026). Code entscheidet, kein
Modellurteil:

1. Dedupe gegen andere Agenten: hat ein Operator (Router, Claude, jeder Agent im Raum) per
   operator.say oder ein Helfer per Activity/Board in den letzten peer_window_s() Sekunden
   (Default 90, Env VOICEHOOK_DELTA_PEER_WINDOW_S, 0 = aus) fast wörtlich dasselbe gesagt, fällt
   Deltas Satz weg. Kein pauschales Schweigen im Zeitfenster (Produktentscheidung 22.10.): nur der einzelne
   Satz fällt, und nur, wenn mindestens peer_similar() (Default 0,8, Env
   VOICEHOOK_DELTA_PEER_SIMILAR) seiner Kernbegriffe in EINER einzigen Peer-Aussage stehen (nie
   aus mehreren zusammengesucht). Ein Satz mit zwei Kernbegriffen ("Calendly läuft wieder.") zählt
   nur, wenn beide in derselben Peer-Aussage stehen.
2. Nur Ergebnisse, keine Handgriffe: Teilsätze über bloße Handgriffe ("Moment, ich schau
   kurz", "Ich habe X ausgeführt", "ich habe den Befehl abgesetzt") und rohe Tool-Namen
   (SendMessage, Bash, Grep, curl, gh, ssh ...) werden nie gesprochen. results_only() kürzt
   einen Satz auf seine Ergebnis-Teilsätze oder gibt None zurück; Ergebnis-Sätze mit Inhalt
   ("Calendly läuft wieder, vier Kunden grün") bleiben unverändert.

Benutzt von outfilter.SpeechFilter (Deltas Ausgabe, satzweise) und activity.speakable (Feed-
Zeilen, bevor sie in Deltas Kontext kommen). Logs nur Metadaten.
"""

from __future__ import annotations

import os
import re
from collections import deque
from collections.abc import Callable, Iterable

_I = re.IGNORECASE

# ----- rohe Tool-Namen ----------------------------------------------------------------
# Eindeutig: immer ein Werkzeug, egal wie geschrieben
_TOOL_UNAMBIG = (r"SendMessage|BashOutput|Bash|Grep|Glob|WebFetch|WebSearch|TodoWrite|ToolSearch"
                 r"|MultiEdit|NotebookEdit|NotebookRead|KillShell|mcp__[\w-]+")
# Shell-Befehle: nur klein geschrieben ("SSH-Zugang geht wieder" ist Inhalt)
_TOOL_SHELL = r"curl|wget|ssh|scp|rsync|gh|git|jq|sed|awk|kubectl|wrangler|psql|npx|uvx"
# Mehrdeutig ("der Agent", "Read" als Wort): nur mit Werkzeug-Zusatz ("Agent-Tool", "Read call")
_TOOL_AMBIG = r"Read|Edit|Write|Agent|Task|Skill|Monitor|LS"
_TOOL_TAIL = r"(?:[-\s](?:Tool|Werkzeug|Befehl|Kommando|Aufruf|Call|tool|command|call))"
_PRE = (r"(?:(?:per|via|mit|über|ueber|using|with|through|by)\s+)?"
        r"(?:(?:dem|den|der|das|einem|einen|the|a)\s+)?")
_TOOL_WORD = re.compile(
    r"(?<![\w-])(?:(?i:" + _TOOL_UNAMBIG + r")" + _TOOL_TAIL + r"?"
    r"|(?:" + _TOOL_SHELL + r")" + _TOOL_TAIL + r"?"
    r"|(?:" + _TOOL_AMBIG + r")" + _TOOL_TAIL + r"|(?:" + _TOOL_AMBIG + r")(?=\())(?![\w-])(?:\([^)]*\))?")
_TOOL_PHRASE = re.compile(r"\s*(?<![\w-])(?i:" + _PRE + r")" + _TOOL_WORD.pattern)
# Kopf einer Hook-Zeile "Bash: ..." (activity.speakable_lines)
TOOL_LABEL = re.compile(r"^(?:" + _TOOL_UNAMBIG + r"|" + _TOOL_AMBIG + r"|" + _TOOL_SHELL + r")$", _I)


def has_tool_name(text: str | None) -> bool:
    """Steht ein roher Tool-Name als Wort in `text`?"""
    return bool(text) and bool(_TOOL_WORD.search(text))


def is_tool_label(label: str | None) -> bool:
    """Ist `label` (Kopf einer Feed-Zeile ohne Doppelpunkt) ein Tool-Name?"""
    return bool(label) and bool(TOOL_LABEL.match(label.strip()))


# ----- Handgriffe -----------------------------------------------------------------------
_ME = r"(?:ich|wir|i|we)"
# (a) Nachschauen ohne Ergebnis, nur erste Person (Delta schaut nie selbst nach). Nicht der
# Haltesatz "Ich prüfe das gerade." und nicht "let me check" / "I'm checking" (feste Wartesätze).
_LOOK = re.compile(
    r"\b(?:ich|wir)\s+(?:\w+\s+){0,2}?(?:nach|rein|ge|nachge|reinge)?(?:schau\w*|guck\w*|check\w*)\b"
    r"|\b(?:ich|wir)\s+(?:\w+\s+){0,2}?(?:seh\w*|sieh\w*)\s+(?:\w+\s+){0,2}?nach\b"
    r"|\b(?:ich|wir)\s+(?:prüf\w*|pruef\w*|such\w*|les\w*)\s+(?:\w+\s+)?(?:kurz|mal|schnell|nach)\b"
    r"|\blass\s+(?:mich|uns)\s+(?:\w+\s+){0,2}?(?:schauen|gucken|nachsehen|nachschauen|prüfen|checken)\b"
    r"|\blet\s+me\s+(?:\w+\s+){0,2}?(?:look|have\s+a\s+look|take\s+a\s+look|dig)\b"
    r"|\bi(?:'ll|\s+will)\s+(?:\w+\s+){0,2}?(?:look|have\s+a\s+look|take\s+a\s+look)\b"
    r"|\bi(?:'m|\s+am)\s+(?:just\s+|quickly\s+)?looking\b", _I)
# (b) Ausführen/Absetzen: Ausführ-Verb + (erste Person oder Werkzeug-Gegenstand)
_EXEC = re.compile(
    r"\b(?:ausgeführt|ausgefuehrt|ausführen|ausfuehren|abgesetzt|absetzen|aufgerufen|aufrufen"
    r"|abgeschickt|losgeschickt|ran|run|executed|execute|running|fired\s+off|invoked|issued)\b"
    r"|\b(?:führ\w*|fuehr\w*)\b.*\baus\b|\bsetz\w*\b.*\bab\b|\bruf\w*\b.*\bauf\b", _I)
_EXEC_WHO = re.compile(
    r"\b" + _ME + r"(?:'ve|'ll|'m)?\b"
    r"|\b(?:befehl\w*|kommando\w*|skript\w*|script\w*|tool\w*|werkzeug\w*|aufruf\w*|command\w*"
    r"|request\w*|query|queries|abfrage\w*|anfrage\w*|call)\b", _I)
_EXEC_GENERIC = re.compile(
    r"\b(?:befehl\w*|kommando\w*|skript\w*|script\w*|tool\w*|werkzeug\w*|aufruf\w*|command\w*"
    r"|request\w*|query|abfrage\w*|anfrage\w*|call)\b", _I)
_RESULT = re.compile(
    r"\d|\b(?:grün|gruen|rot|fertig|erledigt|erfolgreich|fehlgeschlagen|gemergt|deployt|läuft|laeuft"
    r"|live|behoben|bestanden|gefunden|kaputt|green|red|done|passed|failed|merged|deployed|works"
    r"|working|fixed|found|broken|success\w*)\b", _I)
_FILLER = re.compile(
    r"^\W*(?:(?:kurz(?:en)?|einen|nur|just|one|a)\s+)?(?:moment|sekunde|augenblick|sec|second"
    r"|okay|ok|gut|so|also|alles\s+klar|alright|hold\s+on|na\s+gut|ja)\W*$", _I)
# Teilsatz-Grenzen: Komma, Semikolon, Doppelpunkt, Gedankenpause, "und"/"and"
_SPLIT = re.compile(r"(\s*[,;:]\s+|\s+(?:und|and|dann|then)\s+)", _I)


def _is_exec(clause: str) -> bool:
    return bool(_EXEC.search(clause)) and bool(_EXEC_WHO.search(clause))


def _generic_exec(clause: str) -> bool:
    """Ausführ-Satz ohne eigenen Gegenstand ("Ich habe den Befehl abgesetzt", "Ich habe X ausgeführt")."""
    return bool(_EXEC_GENERIC.search(clause)) or len(clause.split()) <= 4


def handgriff(text: str | None, *, look: bool = True) -> bool:
    """Ist `text` (ein Teilsatz) ein bloßer Handgriff ohne Ergebnis? `look`=False (Solo: Delta
    ist der Agent, "Moment, ich schau kurz." ist dort der feste Wartesatz) prüft nur Ausführen."""
    s = (text or "").strip()
    if not s:
        return False
    if look and _LOOK.search(s) and not _RESULT.search(s):
        return True
    return _is_exec(s) and not _RESULT.search(s)


def _strip_tools(clause: str) -> tuple[str, bool]:
    out, n = _TOOL_PHRASE.subn("", clause)
    if not n:
        return clause, False
    out = re.sub(r"\s{2,}", " ", out).strip(" ,;:-")
    return out, True


def results_only(sentence: str | None, *, look: bool = True) -> str | None:
    """`sentence` ohne Handgriff-Teilsätze und ohne rohe Tool-Namen; None, wenn kein Ergebnis
    bleibt. Unveränderter Satz, wenn nichts zu tun ist (Positivkontrolle)."""
    s = sentence or ""
    core = s.strip()
    if not core:
        return sentence
    tail_m = re.search(r"[.!?…]+[\"'»«)\]]*\s*$", core)
    end = tail_m.group(0).strip() if tail_m else ""
    body = core[:tail_m.start()] if tail_m else core
    lead = s[:len(s) - len(s.lstrip())]
    trail = s[len(s.rstrip()):]
    parts = _SPLIT.split(body)
    clauses, seps = parts[0::2], [""] + parts[1::2]
    sentence_result = bool(_RESULT.search(body))
    keep: list[tuple[str, str]] = []
    changed = False
    for sep, clause in zip(seps, clauses, strict=True):
        c, stripped = _strip_tools(clause)
        if stripped:
            changed = True
            # Werkzeug-Teilsatz bleibt nur mit Ergebnis ("per Bash die Tests, alle grün")
            if len(c.split()) <= 2 and not _RESULT.search(c) or not sentence_result:
                continue
        if look and _LOOK.search(c) and not _RESULT.search(c):
            changed = True
            continue
        if _is_exec(c) and not _RESULT.search(c) and (_generic_exec(c) or not sentence_result):
            changed = True
            continue
        keep.append((sep, c))
    if not changed:
        return sentence
    if keep and all(_FILLER.match(c) for _, c in keep):
        keep = []
    if not keep:
        return None
    text = keep[0][1] + "".join(sep + c for sep, c in keep[1:])
    text = text.strip(" ,;:-")
    if not text:
        return None
    text = text[0].upper() + text[1:]
    return lead + text + (end or ".") + trail


# ----- Dedupe gegen andere Agenten ----------------------------------------------------------
PEER_WINDOW_S = 90.0
PEER_MIN_STEMS = 2      # "Ja, genau." (0) und "Läuft." (1) nie
PEER_FULL_BELOW = 3     # unter drei Kernbegriffen: alle müssen in EINER Peer-Aussage stehen
PEER_SIMILAR = 0.8      # ab drei Kernbegriffen: so viele davon in EINER Peer-Aussage = fast identisch


def peer_similar() -> float:
    """VOICEHOOK_DELTA_PEER_SIMILAR (Default 0,8); > 1 = nie, ungültig oder <= 0 -> Default."""
    try:
        v = float(os.environ.get("VOICEHOOK_DELTA_PEER_SIMILAR", PEER_SIMILAR))
    except (TypeError, ValueError):
        return PEER_SIMILAR
    return v if v > 0 else PEER_SIMILAR


def peer_window_s() -> float:
    """VOICEHOOK_DELTA_PEER_WINDOW_S (Default 90 s); 0 = aus, ungültig -> Default."""
    try:
        v = float(os.environ.get("VOICEHOOK_DELTA_PEER_WINDOW_S", PEER_WINDOW_S))
    except (TypeError, ValueError):
        return PEER_WINDOW_S
    return v if v >= 0 else PEER_WINDOW_S


def repeats_peer(sentence: str, peer_texts: Iterable[str]) -> bool:
    """Sagt `sentence` fast wörtlich dasselbe wie EINE Peer-Aussage? Kernbegriffe wie
    relay.say_covered (Wortstamm, ohne Füllwörter), je Peer-Aussage einzeln verglichen."""
    from .relay import _stems  # noqa: PLC0415  (relay importiert dieses Modul)

    texts = [t for t in peer_texts if t]
    need = _stems(sentence)
    if not texts or len(need) < PEER_MIN_STEMS:
        return False
    th = 1.0 if len(need) < PEER_FULL_BELOW else peer_similar()
    return any(len(need & _stems(t)) / len(need) >= th for t in texts)


class PeerLog:
    """Was andere Agenten im Raum zuletzt gesagt bzw. gemeldet haben, mit Zeitpunkt und Quelle
    ("say": operator.say, hörbar; "helper": Helfer-Activity/Board)."""

    def __init__(self, clock: Callable[[], float], maxlen: int = 200) -> None:
        self._clock = clock
        self._items: deque[tuple[float, str, str]] = deque(maxlen=maxlen)

    def add(self, text: str | None, source: str = "say", *, refresh: bool = True) -> None:
        t = " ".join(str(text or "").split())
        if not t:
            return
        for i, (_at, src, old) in enumerate(self._items):
            if old == t and src == source:
                if not refresh:
                    return
                del self._items[i]
                break
        self._items.append((self._clock(), source, t))

    def add_board(self, board: dict | None) -> None:
        """Board eines Helfers: "macht gerade" und Erledigtes (Offenes ist kein Ergebnis)."""
        if not isinstance(board, dict):
            return
        self.add(board.get("doing"), "helper", refresh=False)
        for d in board.get("done") or []:
            self.add(d, "helper", refresh=False)

    def recent(self, sources: Iterable[str] = ("say", "helper"),
               window_s: float | None = None) -> list[str]:
        win = peer_window_s() if window_s is None else window_s
        if win <= 0:
            return []
        now, want = self._clock(), set(sources)
        return [t for at, src, t in self._items if src in want and now - at <= win]
