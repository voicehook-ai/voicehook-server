"""Statusboard und Aktivitätslog per Sprache öffnen und schließen (Produktentscheidung 10.10.2026).

"Zeig mir das Statusboard", "Log ausblenden", "show me the status board", "hide the
activity log", "zeig Board und Log": der CODE erkennt die Steuerphrase (parse_ui,
deterministische Muster, kein Modellurteil), der Worker schickt den Menschen im Raum ein
Datenpaket TOPIC_UI {panel: board|log, open: bool} (der Browser schaltet dieselben
Toggles wie per Klick) und Delta bestätigt mit einem festen Satz statt einer LLM-Antwort.

Eng gefasst wie statustakt.parse_takt: nur kurze Äußerungen (<= SHORT_MAX Wörter) mit
genau einer Richtung (öffnen ODER schließen), mindestens einem Panel und sonst nur Füll-
wörtern. "Das Statusboard ist gut" oder "Was steht im Log?" lösen nichts aus.
Logs ohne Inhalte, nur Panel und Richtung.
"""

from __future__ import annotations

import re

from . import lang as call_lang

TOPIC_UI = "delta.ui"   # Worker -> Menschen: {panel: "board"|"log"|"decisions"|"ring", open: bool}
PANELS = ("board", "log", "decisions", "ring")   # ring: Ring an/aus (Produktentscheidung 19.10.), open = an
BOTH = ("board", "log")   # "beide"/"both" meint Statusboard und Aktivitätslog
SHORT_MAX = 10

_BOARD = re.compile(
    r"\b(?:status\s*-?\s*board|statusboard|statustafel|board|status\s+tafel)\b")
_LOG = re.compile(
    r"\b(?:aktivitäts\s*-?\s*log|aktivitaets\s*-?\s*log|aktivitätslog|aktivitaetslog"
    r"|aktivitätsprotokoll|aktivitaetsprotokoll|aktivitäten|aktivitaeten|activity\s+log"
    r"|activity\s+feed|activity|log|logs|protokoll|feed)\b")
# Decision Board (decisions.py, Produktentscheidung 10.10.): "zeig die Entscheidungen", "hide decisions"
_DEC = re.compile(
    r"\b(?:entscheidungen|entscheidungs\s*-?\s*board|entscheidungsboard|decision\s*-?\s*board"
    r"|decisions)\b")
_BOTH = re.compile(r"\b(?:beide|beides|both)\b")
# Ring an/aus (Produktentscheidung 19.10.): "Ring aus", "Kringel an", "turn the ring off"; nie "ring me (up)"
_RING = re.compile(r"\b(?:kringel|ring)\b(?!\s+(?:me|us|him|her|them|you)\b)")

# Richtung: Verb davor ("zeig mir das Board") oder Partikel danach ("Board auf", "Log weg")
_OPEN = re.compile(
    r"\b(?:zeig|zeige|zeigen|öffne|oeffne|öffnen|oeffnen|einblenden|blend|blende|anzeigen"
    r"|aufmachen|aufklappen|show|open|display|bring\s+up|pull\s+up|unhide)\b"
    r"|\b(?:mach|mache)\b(?=.*\bauf\b)|\bauf\b$|\b(?:ein|an|on|up)\b$")
_CLOSE = re.compile(
    r"\b(?:schließ|schließe|schliess|schliesse|schließen|schliessen|ausblenden|verstecke"
    r"|verstecken|versteck|zumachen|zuklappen|wegmachen|hide|close|dismiss|collapse)\b"
    r"|\b(?:mach|mache)\b(?=.*\b(?:zu|weg)\b)|\b(?:blend|blende)\b(?=.*\baus\b)"
    r"|\b(?:zu|weg|aus|off|away)\b$")
# "blend ... ein" ist öffnen, "blend ... aus" schließen: das Verb allein entscheidet nicht
_BLEND = re.compile(r"\b(?:blend|blende)\b")

_ALLOWED = frozenset([
    "bitte", "mal", "mir", "uns", "doch", "das", "den", "die", "dem", "der", "dein", "deine",
    "deinen", "mein", "meine", "und", "auch", "kurz", "delta", "jetzt", "noch", "wieder", "ok",
    "okay", "kannst", "du", "könntest", "koenntest", "ich", "will", "möchte", "moechte",
    "gerne", "gern", "danke", "ja", "hey", "bitteschön", "einmal", "sofort", "schnell",
    "mach", "mache", "blend", "blende", "auf", "zu", "weg", "ein", "an", "aus",
    "please", "the", "me", "my", "your", "and", "also", "now", "again", "can", "could", "you",
    "would", "i", "want", "to", "quickly", "just", "hey", "thanks", "yes", "on", "off", "up",
    "away", "both", "beide", "beides", "s", "d", "ll",
    "turn", "switch", "schalt", "schalte",   # "turn the ring off", "schalte den Ring aus"
])
_WORD = re.compile(r"[\wäöüß]+", re.UNICODE)


def parse_ui(text: str | None) -> list[tuple[str, bool]] | None:
    """Steuerphrase -> [(panel, open), ...] (board vor log), sonst None."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.lower().replace("’", "'").split())
    t = re.sub(r"[.!?,;:]+", " ", t).strip()
    t = " ".join(t.split())
    words = _WORD.findall(t)
    if not words or len(words) > SHORT_MAX:
        return None
    panels = []
    t_bl = _DEC.sub(" ", t)   # "decision board" ist das Decision Board, nicht das Statusboard
    if _BOARD.search(t_bl):
        panels.append("board")
    if _LOG.search(t_bl):
        panels.append("log")
    if _DEC.search(t):
        panels.append("decisions")
    if _RING.search(t):
        panels.append("ring")
    if _BOTH.search(t) and not panels:
        panels = list(BOTH)
    if not panels:
        return None
    opens, closes = bool(_OPEN.search(t)), bool(_CLOSE.search(t))
    if _BLEND.search(t):  # "blend das Log aus" ist schließen, nicht öffnen
        opens = opens and not re.search(r"\baus\b", t)
    if opens == closes:
        return None  # keine oder widersprüchliche Richtung
    rest = t
    for pat in (_DEC, _BOARD, _LOG, _BOTH, _RING, _OPEN, _CLOSE):
        rest = pat.sub(" ", rest)
    if any(w not in _ALLOWED for w in _WORD.findall(rest)):
        return None
    return [(p, opens) for p in panels]


_NAME = {"board": "Statusboard", "log": "Aktivitätslog", "decisions": "Entscheidungen", "ring": "Ring"}
_NAME_EN = {"board": "Status board", "log": "Activity log", "decisions": "Decisions", "ring": "Ring"}
_PLURAL = {"decisions"}


def confirm_ui(changes: list[tuple[str, bool]]) -> str:
    """Fester Bestätigungssatz in der Call-Sprache ("Statusboard ist offen."). Delta behauptet
    nichts, was nicht auf jedem Gerät stimmt: beide öffnen = "Ich öffne Board und Log.", das
    Handy zeigt dann das Board (der Toast im Browser nennt, was offen ist)."""
    en = call_lang.is_en()
    if [p for p, _o in changes] == ["ring"]:   # Ring ist an/aus, nicht offen/zu
        on = changes[0][1]
        return ("The ring is on." if on else "The ring is off.") if en else ("Der Ring ist an." if on else "Der Ring ist aus.")
    names = [(_NAME_EN if en else _NAME)[p] for p, _o in changes]
    is_open = changes[0][1]
    if len(names) > 1 and is_open:
        # Handy zeigt nur ein Panel (Sheet): ein Satz, der auf jedem Gerät stimmt
        if [p for p, _o in changes] == list(BOTH):
            return "Opening the board and the log." if en else "Ich öffne Board und Log."
        low = [names[0]] + [n[0].lower() + n[1:] for n in names[1:]] if en else names
        return (f"Opening {' and '.join(x[0].lower() + x[1:] for x in low)}." if en
                else f"Ich öffne {' und '.join(names)}.")
    plural = len(names) > 1 or changes[0][0] in _PLURAL
    if en:
        state = "open" if is_open else "closed"
        if len(names) > 1:
            return f"{names[0]} and {' and '.join(n[0].lower() + n[1:] for n in names[1:])} are {state}."
        return f"{names[0]} {'are' if plural else 'is'} {state}."
    state = "offen" if is_open else "zu"
    if len(names) > 1:
        return f"{' und '.join(names)} sind {state}."
    return f"{names[0]} {'sind' if plural else 'ist'} {state}."
