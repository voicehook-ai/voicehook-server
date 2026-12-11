"""Sofort-Bestätigung eines Nutzer-Turns an den Agenten (Inhaber, Live 20.10.2026, Solo).

Sagte Inhaber etwas, das an Claude Code ging (lange Ansage), sagte Delta GAR NICHTS: das
Delta-Gate (Operator hat gerade gesprochen) ließ nur den Wartesatz zu, die Wartesatz-Drossel
(einer je 20 s, global) hatte ihn schon verbraucht, und eine wartende Operator-say hatte
Vorrang vor jeder eigenen Antwort. Jetzt sagt Delta nach so einem Turn genau EINE kurze,
variierte Bestätigung, die den Zuständigen nennt ("Okay, Router schaut sich das an.", seit
23.10. ohne Worte aus dem Nutzersatz, siehe _POOL), danach wartet er auf die Antwort des Agenten.

Live-Bug 21.10.2026 (Inhaber, Raum cobalt-solar-brisk-CS5W): jede längere Äußerung bekam
eine Bestätigung mit wörtlichem Echo ("Das dauert aber sehr lange." -> "Notiert: dauert sehr
lange. Mach ich."; "Wieder dumme Meldungen von Delta" -> "..., mach ich."). Jetzt bestätigt
Delta nur einen echten Auftrag (is_command: Imperativ vorn, oder Bitte bzw. "kannst du" mit
Auftragsverb); Beschwerden, Feststellungen, Ausrufe und Diktat bekommen keine Bestätigung.
Seit 23.10. (Live-Bug Wortsalat) enthält die Bestätigung keine Worte aus dem Nutzersatz mehr,
sie nennt nur den Zuständigen (_POOL).

Reine Logik, deterministisch, kein Modell, nie eine erfundene Zusage. Die Wirkung (wann,
Vorrang vor der Queue, nie über eine laufende Äußerung) baut relay.py.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable

ACK_MIN_WORDS = 4      # weniger Wörter: keine Bestätigung ("ja", "mhm", "stopp", "mach weiter")
ACK_STALE_S = 6.0      # länger nicht sprechbar (laufende Äußerung): Bestätigung entfällt

_WORD = re.compile(r"[\wÄÖÜäöüß][\wÄÖÜäöüß'’-]*")
_SENT_END = re.compile(r"[.!?;:]+(?:\s+|$)")

def _wordset(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _words(text: str) -> list[str]:
    return _WORD.findall(text or "")


def enough_words(text: str | None) -> bool:
    """Mehr als ein paar Wörter? (Füllwörter/Stopp prüft relay.py zusätzlich.)"""
    return len(_words(text or "")) >= ACK_MIN_WORDS


def _strip_names(text: str, names: list[str]) -> str:
    for n in sorted({n for n in names if n}, key=len, reverse=True):
        esc = re.escape(n)
        text = re.sub(rf"^\W*(?:hey\W+|hallo\W+|ok(?:ay)?\W+)?{esc}\b\W*", "", text, flags=re.IGNORECASE)
        text = re.sub(rf",\s*{esc}\W*$", "", text, flags=re.IGNORECASE)
    return text


# ── Auftrag oder nicht (Live-Bug 21.10.) ─────────────────────────────────────────────
# Auftragsverben als Imperativ ("bau", "prüf") bzw. mit Endung ("schicken", "prüfe").
_VERB_DE = (
    r"mach|bau|schreib|erstell|deploy|fix|reparier|lösch|loesch|push|merg|implementier|"
    r"programmier|recherchier|such|installier|start|test|prüf|pruef|schick|send|änder|aender|"
    r"lad|öffn|oeffn|hol|zeig|dreh|setz|füg|fueg|entfern|trag|leg|stell|kümmer|kuemmer|sorg|"
    r"check|räum|raeum|aktualisier|updat|bereit|ruf|probier|versuch|beheb|schalt|verschieb|"
    r"kopier|benenn|speicher|schließ|schliess|notier|merk|frag|antwort|beantwort|plan|zieh|"
    r"wechsel|bring|teil|formulier|übersetz|uebersetz|fass|analysier|vergleich|samm(?:e)?l|"
    r"erinner|bestell|buch|kauf|lies|lesen|nimm|nehmen|gib|geben|hilf|helfen|sieh|sehen|"
    r"guck|schau|mail|druck|export|import|lös|loes"
)
_VERB_EN = (
    r"build|write|create|deploy|fix|delete|remove|implement|research|search|look\s+up|"
    r"install|run|send|change|refactor|review|read|load|open|show|fetch|pull\s+up|check|"
    r"make|add|put|set|turn|take|move|update|test|merge|push|start|restart|find|get|give|"
    r"schedule|draft|reply|call|email|mail|prepare|rename|copy|clean|close|tell|ask"
)
_VERB_ANY = re.compile(rf"\b(?:{_VERB_DE})(?:e|en|n|st)?\b|\b(?:{_VERB_EN})\b", re.IGNORECASE)
_VERB_START = re.compile(rf"(?:{_VERB_DE})e?\b|(?:{_VERB_EN})\b", re.IGNORECASE)
# Auch Hauptwörter: vorn ohne Endung kein Auftrag ("Mail ist raus", "Test läuft nicht")
_NOUNISH = _wordset("mail test plan druck buch export import")
# Vorn im Satz ohne Inhalt: Füllwörter und Anschlüsse ("Okay, dann bau ...").
_LEAD_SKIP = _wordset("""ja jo okay ok also und dann jetzt bitte mal hey hallo so gut na super
prima perfekt klar alles schön danke nun noch außerdem ausserdem erstmal zuerst einfach
yes yeah and then now please so well alright right""")
# "schau mal", "guck mal", "stell dir vor", "hör zu": Gesprächsmarken, kein Auftrag
_NOT_TASK_START = re.compile(
    r"^(?:schau|guck|sieh|look)\b(?!.*\b(?:dir|euch|nach|rein|ob|into|at)\b)"
    r"|^stell\w*\s+(?:dir|euch)\s+vor\b|^(?:hör|hoer|hört|warte|wart|moment|listen|wait)\b",
    re.IGNORECASE)
# Bitte an den Agenten: zählt nur zusammen mit einem Auftragsverb im selben Satz
_REQUEST = re.compile(
    r"\b(?:kannst|könntest|koenntest|würdest|wuerdest|magst|willst)\s+du\b|\bbitte\b"
    r"|\bdu\s+(?:sollst|musst|müsstest|muesstest)\b"
    r"|\bich\s+(?:will|möchte|moechte|hätte\s+gern|haette\s+gern),?\s+dass\b|\blass\s+uns\b"
    r"|\b(?:can|could|would|will)\s+you\b|\bplease\b|\bi\s+(?:want|need)\s+you\s+to\b"
    r"|\blet'?s\b|\blet\s+us\b",
    re.IGNORECASE)
def _sentences(text: str | None, names: list[str] | None = None) -> list[str]:
    from .delta_turn import strip_address  # noqa: PLC0415

    t = _strip_names(strip_address(text or ""), list(names or []))
    return [s.strip() for s in _SENT_END.split(t) if s.strip()]


def _command_sentence(sent: str) -> tuple[bool, str | None]:
    """(Auftrag?, Imperativ vorn oder None). Code entscheidet, kein Modell."""
    words = _words(sent)
    i = 0
    while i < len(words) and words[i].lower() in _LEAD_SKIP:
        i += 1
    if i >= len(words):
        return False, None
    rest = " ".join(words[i:])
    if _NOT_TASK_START.search(rest):
        return False, None
    m = _VERB_START.match(rest)
    if m and len(words) - i >= 2 and words[i].lower() not in _NOUNISH:
        return True, words[i]
    if _REQUEST.search(sent) and _VERB_ANY.search(sent):
        return True, None
    return False, None


def is_command(text: str | None, names: list[str] | None = None) -> bool:
    """Ein echter Auftrag an den Agenten (Imperativ, Bitte, "kannst du ... schicken")?
    Beschwerden, Feststellungen, Ausrufe und Diktat-Fragmente sind keiner."""
    return any(_command_sentence(s)[0] for s in _sentences(text, names))


# Live-Bug 23.10.2026 (Inhaber, Raum lucid-vivid-nova-Z3WT, Solo mit Router): "Alles klar, sinnvoll
# unterscheiden normale Frage Denkbudget braucht, ich kümmer mich." Zwei Fehler: (1) die Stichworte
# ({g}, ack_gist) spiegelten das Rohtranskript samt Erkennungsfehlern als Wortsalat zurück, (2) "ich
# kümmer mich" behauptete eine eigene Handlung, zuständig war der Router. Jetzt: nie Worte aus dem
# Nutzersatz, die Bestätigung nennt ehrlich den Zuständigen ({n} = Label des Agenten, ohne Label
# "dein Agent"), in Solo wie im Relay; Delta bestätigt sofort (kurze Latenz, Inhaber: gewollt).
_POOL = {
    "de": ("Okay, {n} schaut sich das an.", "Alles klar, {n} ist dran.",
           "Okay, das geht an {n}.", "Gut, {n} kümmert sich darum."),
    "en": ("Got it, {n} is taking that.", "Okay, {n} is on it.",
           "Sure, that goes to {n}.", "Alright, {n} will handle it."),
}


class AckPool:
    """Variante aus dem Pool, nie zweimal dieselbe hintereinander (je Sprache)."""

    def __init__(self, rng: Callable[[int], int] | None = None) -> None:
        self.rng = rng or (lambda n: random.randrange(n))
        self.last: dict[str, int] = {}

    def line(self, name: str | None, *, en: bool) -> str:
        """Bestätigung mit dem Zuständigen, nie mit Worten aus dem Nutzersatz."""
        from .guide import agent_refs  # noqa: PLC0415

        key = "en" if en else "de"
        pool = _POOL[key]
        prev = self.last.get(key)
        options = [i for i in range(len(pool)) if i != prev]
        i = options[self.rng(len(options)) % len(options)]
        self.last[key] = i
        n = (name or "").strip() or agent_refs(None)["nom"]
        line = pool[i].format(n=n)
        return line[:1].upper() + line[1:]
