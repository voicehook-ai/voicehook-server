"""Erledigungs-Behauptungen ohne Beleg (Produktentscheidung 26.10.2026, "Delta lügt", Call lunar-onyx-ember-9KAH):
Delta sagte, etwas sei korrigiert, ohne dass Board, Activity oder eine Erledigt-Zeile eines Agenten
es belegte. Die Regel steht im Prompt (awareness.NO_UNBACKED_*); entscheiden muss Code
(Kein Modellurteil als Gate). Deterministisch, ohne Zeitlimit:

check(sentence, log, solo=..., en=...) -> Satz unverändert | mit "Laut <Agent>: " | Ersatzsatz.
  * Behauptung = Erledigt-Muster in Passiv oder erster Person (ist korrigiert, habe ich behoben, wurde
    gefixt, is live, fixed, done ...). Fragen, Plan/Gegenwart ("wird korrigiert") und Sätze, die schon
    "laut/according to <Agent>" nennen, bleiben.
  * Beleg = Eintrag im EvidenceLog, der mindestens
    einen Inhaltsstamm (erste 5 Zeichen eines Worts ab 4 Buchstaben, ohne Füllwörter und ohne das
    Erledigt-Wort) mit dem Satz teilt. Ohne Inhaltswort im Satz ("Das ist korrigiert.") zählt nur die
    neueste Erledigt-Zeile. Was im EvidenceLog landet, entscheidet relay.py: Erledigt-Zeilen der Boards
    (operator.status), Zeilen der Helfer, Erledigt-Karten, Kanban-Belege und die Activity-Zeilen, die Delta
    ansagen soll (relay._line_is_evidence). Andere Activity-Zeilen (Werkzeug-Aufrufe, Zeilen ohne Ansage) sind
    KEIN Beleg; dieser Kommentar behauptete das bis 08.12. pauschal.
  * Kein Beleg: "Dafür habe ich noch keine Bestätigung." Der Ausgabefilter gibt den Nutzerwunsch
    vorher echt weiter, wenn er kann (refusal_handoff, "Gebe ich an <Agent> weiter."). Früher stand hier
    "Das habe ich an <Agent> weitergegeben" ohne Weitergabe: selbst eine erfundene Zustellung (09.11.).
  * Zustellung (Team 09.11., Call cobalt-vector-bright-WUN5: Delta sagte "an Milan und Kolja verteilt",
    verteilt hatte niemand): verteilt, zugeteilt, beauftragt, weitergegeben, zugestellt ... zählt wie
    Erledigt, also nur mit Beleg und mit Quelle ("Laut Nele: ...").
  * Arbeitsstand Dritter (derselbe Call: "Milan arbeitet schon an der Bonago-Demo", vor jeder
    Zustellung): "<Name> arbeitet an / ist dran / kümmert sich" nur mit Beleg, der den Namen trägt
    (Meldung von <Name> oder eine Meldung, die <Name> nennt), sonst "Einen Stand von <Name> habe ich
    noch nicht."
  * Solo: die Prüfung läuft auch dort (relay._claim_check hat keine Ausnahme); "dort keine Prüfung" stand
    hier bis 08.12. und stimmte nicht.
"""

from __future__ import annotations

import contextlib
import re
from collections import deque
from collections.abc import Callable

from .abilities import AbilityLog

_I = re.IGNORECASE
_DONE_DE = (r"korrigiert|behoben|erledigt|fertig|gefixt|gefixed|umgesetzt|gemacht|repariert|gelöst|"
            r"deployt|live(?:\s+gegangen)?|gemergt|abgeschlossen|eingebaut|angepasst|aktualisiert|angelegt|"
            r"erstellt|eingetragen")
_DONE_EN = r"fixed|corrected|resolved|done|finished|completed|deployed|merged|implemented|repaired|live|updated|created"
# Zustellung (Team 09.11.): wie Erledigt nur mit Beleg
_DELIVER_DE = (r"verteilt|zugeteilt|zugewiesen|delegiert|zugestellt|übergeben|uebergeben|beauftragt|"
               r"weitergegeben|weitergeleitet|zugeschickt")
_DELIVER_EN = (r"assigned|distributed|delegated|dispatched|forwarded|handed\s+(?:it\s+|that\s+|this\s+)?over|"
               r"passed\s+(?:it\s+|that\s+|this\s+)?(?:on|along)")
_DONE_DE = _DONE_DE + "|" + _DELIVER_DE
_DONE_EN = _DONE_EN + "|" + _DELIVER_EN
DELIVERY = re.compile(r"\b(?:" + _DELIVER_DE + "|" + _DELIVER_EN + r")\b", re.IGNORECASE)

CLAIM = re.compile(
    r"\b(?:ist|sind|wurde|wurden|war|waren)\s+(?:\w+\s+){0,2}(?:" + _DONE_DE + r")\b|"
    r"\b(?:habe|hab|haben)\s+(?:ich|wir)\b[^.!?]{0,60}\b(?:" + _DONE_DE + r")\b|"
    r"\bich\s+(?:habe|hab)\b[^.!?]{0,60}\b(?:" + _DONE_DE + r")\b|"
    r"\b(?:is|are|was|were|has\s+been|have\s+been|got)\s+(?:\w+\s+){0,2}(?:" + _DONE_EN + r")\b|"
    r"\bi(?:'ve|\s+have|\s+just)?\s+(?:\w+\s+){0,2}(?:" + _DONE_EN + r")\b|"
    r"\b(?:fixed|done)\b|"
    r"\ban\s+[^.!?]{1,60}?\b(?:" + _DELIVER_DE + r")\b|\bto\s+[^.!?]{1,60}?\b(?:" + _DELIVER_EN + r")\b",
    _I)
_CLAIM_WORD = re.compile(r"\b(?:" + _DONE_DE + "|" + _DONE_EN + r")\b", _I)
_SOURCED = re.compile(r"\b(?:laut|according\s+to|meldet|meldete|sagt|says|reports?|reported)\b", _I)
_PLAN = re.compile(r"\b(?:wird|werden|will|wollen|soll|sollen|is\s+going\s+to|will\s+be|noch\s+nicht|not\s+yet)\b"
                   r"[^.!?]{0,40}\b(?:" + _DONE_DE + "|" + _DONE_EN + r")\b", _I)


_STOP = {
    "dass", "habe", "haben", "wurde", "wurden", "jetzt", "schon", "auch", "wird", "sind", "diese", "dieser",
    "dieses", "damit", "dabei", "dann", "aber", "noch", "nicht", "oder", "denn", "weil", "kann", "ganz",
    "that", "this", "have", "been", "were", "with", "from", "just", "also", "your", "they", "them",
    "there", "then", "what", "when", "will", "very", "already", "now",
}
_WORD = re.compile(r"[^\W\d_]{4,}", re.UNICODE)


# Zugriffsabsage (Produktentscheidung 26.10.: Delta sagte "kein Zugriff auf die Chrome-Extension"): Delta kennt
# die Werkzeuge der Agenten nicht, also nie selbst absagen, sondern nachfragen. Auch dritte Person
# und Solo (conversation.says_cannot greift nur in der Ich-Form und nicht in Solo).
ACCESS_REFUSAL = re.compile(
    r"\bkein(?:en?)?\s+(?:[\w-]+\s+){0,2}(?:Zugriff|Zugang)\b|\bkein(?:en)?\s+\w+-(?:Zugriff|Zugang)\b"
    r"|\bohne\s+(?:\w+\s+){0,2}(?:Zugriff|Zugang)\b"
    r"|\bnicht\s+(?:\w+\s+){0,4}zugreifen\b|\bkann\s+(?:\w+\s+){0,4}nicht\s+zugreifen\b"
    r"|\b(?:niemand|keiner|keine?r)\s+(?:\w+\s+){0,3}(?:Zugriff|Zugang|zugreifen)\b"
    r"|\b(?:niemand|keiner)\s+(?:\w+\s+){0,3}(?:kann|darf|hat)\b[^.!?]{0,40}"
    r"\b(?:Browser|Chrome|Tabs?|Zugriff|Zugang|SSH|Server|Box)\b"
    r"|\bno\s+(?:\w+[- ]){0,2}access\b|\b(?:no\s*one|nobody)\s+(?:\w+\s+){0,2}(?:has|have|can)\b[^.!?]{0,30}"
    r"\baccess\b|\b(?:do|does)\s*(?:n't|not)\s+have\s+(?:any\s+)?access\b"
    r"|\b(?:can(?:not|'t)|unable\s+to)\s+(?:\w+\s+){0,2}access\b", _I)


# Eigene Handlung, die Delta nicht kann (Live 27.10. 11:42, bold-pulse-onyx-YD5F: "Ich schaue kurz nach der
# Zwischenablage"): Delta hat keinen Browser, keine Zwischenablage, keine Dateien, kein System.
_OWN_ACTS = (r"schaue|schau|sehe|gucke|prüfe|pruefe|checke|öffne|oeffne|lese|kopiere|füge|speichere|lade|"
             r"durchsuche|suche|klicke|navigiere|rufe\s+\w+\s+auf")
_OWN_OBJ = (r"Zwischenablage|Clipboard|Browser|Tabs?|Datei\w*|Ordner\w*|Terminal|Dateisystem|im\s+System|"
            r"Chrome|Internet|Webseite\w*|Website\w*|Server")
OWN_ACTION = re.compile(
    r"\bich\s+(?:\w+\s+){0,2}(?:" + _OWN_ACTS + r")\b[^.!?]{0,60}?\b(?:" + _OWN_OBJ + r")\b"
    r"|\bi(?:'ll|\s+will|\s+am\s+going\s+to)?\s+(?:\w+\s+){0,2}(?:check|look|open|read|copy|paste|browse|click)\b"
    r"[^.!?]{0,40}?\b(?:clipboard|browser|tabs?|files?|folders?|terminal|internet|website|system)\b", _I)
_NOT_OWN = re.compile(r"\b(?:board|karte|karten|aktivität|aktivitaet|activity|card|frage\w*|ask\w*|router|agent\w*)\b", _I)

# Hersteller-/Modellnamen: nennt Delta einen, der kein Teilnehmer ist, erfindet er ihn.
_VENDORS = re.compile(r"\b(?:claude|opus|sonnet|haiku|gpt|chatgpt|deepseek|grok|llama|qwen|mistral|codex|kimi|glm)\b",
                      _I)


# Erfundene Ursache bzw. Zusage (Live-Call 27.10. drift-swift-ivory-9B93, ~09:29 UTC): auf "wird Gemini
# dazu gezwungen, so zu schreiben?" sagte Delta "lag an einer fehlerhaften Vorlage im Skript. Ich achte
# jetzt darauf ...". Ursache nur mit Beleg (wie Erledigt), eine Zusage über eigenes künftiges Verhalten
# nie: Delta ändert sein Verhalten nicht selbst, das tut nur ein Agent im Code.
CAUSE = re.compile(
    r"\b(?:lag|lagen)\s+(?:(?:wohl|vermutlich|wahrscheinlich|einfach|nur|halt)\s+)*(?:an|am|daran)\b"
    r"|\b(?:liegt|liegen)\s+(?:(?:wohl|vermutlich|wahrscheinlich|einfach|nur|halt)\s+)*(?:daran|an\s+(?:der|dem|den|einer|einem|einen))\b"
    r"|\b(?:das|der|die)\s+(?:problem|fehler|grund)\s+(?:war|ist|lag|liegt)\b"
    r"|\b(?:die\s+)?ursache\s+(?:war|ist|lag|liegt|waren|sind)\b|\bschuld\s+(?:war|ist|waren|sind)\b"
    r"|\b(?:das|es|der\s+fehler)\s+(?:kam|kommt)\s+(?:\w+\s+){0,2}(?:von|durch|daher)\b"
    r"|\bwurde\s+(?:\w+\s+){0,3}(?:verursacht|ausgelöst)\b"
    r"|\b(?:was|is|were|are)\s+(?:\w+\s+){0,2}(?:caused\s+by|due\s+to)\b|\bthe\s+(?:root\s+)?cause\s+(?:was|is)\b"
    r"|\bthat(?:'s|\s+is|\s+was)\s+because\b",
    _I)
PROMISE = re.compile(
    r"\bich\s+(?:achte|passe|schaue)\s+(?:(?:ab\s+)?jetzt\s+|künftig\s+|kuenftig\s+|in\s+zukunft\s+|ab\s+sofort\s+|ab\s+jetzt\s+)?(?:darauf|auf)\b"
    r"|\b(?:das|so\s+etwas|sowas)\s+(?:passiert|kommt)\s+(?:\w+\s+){0,2}nicht\s+(?:wieder|mehr)\b"
    r"|\b(?:künftig|kuenftig|in\s+zukunft|ab\s+sofort|ab\s+jetzt|nächstes\s+mal|naechstes\s+mal)\s+(?:werde|achte|mache|sage|formuliere|spreche)\s+ich\b"
    r"|\bich\s+werde\s+(?:\w+\s+){0,2}(?:künftig|kuenftig|in\s+zukunft|ab\s+sofort|ab\s+jetzt|besser\s+aufpassen|genauer)\b"
    r"|\bi(?:'ll|\s+will)\s+(?:make\s+sure|be\s+more\s+careful|pay\s+(?:more\s+)?attention)\b"
    r"|\b(?:won't|will\s+not)\s+happen\s+again\b|\bfrom\s+now\s+on,?\s+i\b",
    _I)


# Arbeitsstand Dritter (Team 09.11.): "ein Agent arbeitet schon an der Demo", "ein Agent ist dran", "ein Agent kümmert sich".
_NOT_NAME = {"ich", "er", "sie", "es", "wir", "ihr", "das", "der", "die", "man", "jemand", "keiner", "niemand",
             "i", "he", "she", "it", "we", "they", "someone", "nobody", "delta", "du", "you", "wer", "who"}
WORKING = re.compile(
    r"\b(?P<who>[A-ZÄÖÜ][\w-]{1,30})\s+(?:(?:arbeitet|arbeiten|sitzt|sitzen)\s+(?:\w+\s+){0,2}(?:an|dran|daran|drauf)"
    r"|(?:ist|sind)\s+(?:schon\s+|bereits\s+|gerade\s+|jetzt\s+)*(?:dran|daran|drauf|dabei)"
    r"|kümmert\s+sich|kuemmert\s+sich|übernimmt|uebernimmt|hat\s+(?:\w+\s+){0,3}(?:übernommen|angefangen|begonnen))\b"
    r"|\b(?P<who_en>[A-Z][\w-]{1,30})\s+(?:is|are)\s+(?:already\s+|now\s+|currently\s+)*"
    r"(?:working\s+on|on\s+it|handling|taking\s+care\s+of|looking\s+into)\b")


# Echte Weitergaben dieses Jobs (ask_agent, Absage-Netz, Verlauf senden, Anrede mit Namen). Ein
# Zustellungssatz, der einen davon nennt, ist belegt. Inhaltliche Regel statt Frist (Team 09.11.,
# Inhabers "keine stumpfen Limits", AGT-F8): der Beleg gilt bis zur nächsten Meldung von X (Antwort oder
# Aktivität, EvidenceLog.add) bzw. bis zum Call-Ende (ein Job = ein Raum = ein Prozess). Gespeichert
# werden das volle Label und sein Name ("[R] 🧭 ein Agent · Chief of Staff" -> auch "nele").
_handed: dict[str, bool] = {}


def _handed_keys(name: str | None) -> set[str]:
    n = " ".join(str(name or "").split()).casefold()
    return {k for k in (n, _name_word(str(name or "")).casefold()) if k}


def note_handed(name: str | None, *, now: float | None = None) -> None:  # noqa: ARG001  now: alte Aufrufer
    for k in _handed_keys(name):
        _handed[k] = True


def release_handed(name: str | None) -> None:
    """X hat sich gemeldet: die Weitergabe an X belegt keine neue Zustellung mehr."""
    for k in _handed_keys(name):
        _handed.pop(k, None)


def handed_in(sentence: str, *, now: float | None = None) -> str | None:  # noqa: ARG001
    """Name einer offenen echten Weitergabe, den `sentence` nennt (None = keiner)."""
    low = sentence.casefold()
    for n in list(_handed):
        if re.search(r"\b" + re.escape(n) + r"\b", low):
            return n
    return None


# Ersatz für eine Zustellung ohne echten Tool-Aufruf (ein Agent/Team 09.11., ember-nova-ivory-UNAL: 0 Weitergaben,
# 2 vom Gast-Schutz abgelehnt, trotzdem "verteilt" gesagt)
NOT_HANDED_DE = "Das habe ich noch nicht weitergegeben."
NOT_HANDED_EN = "I haven't passed that on yet."

_FIRST = re.compile(r"\b(?:ich|wir|hab|habe|i|we|i've|we've)\b", re.IGNORECASE)


# Inhabers Regel (09.11., Call ember-nova-ivory-UNAL): "Delta darf nie sagen, dass er etwas macht, wo er
# nicht bewiesen weiß, dass das gemacht wird." Jede Tat eines bekannten Agenten in einer Aussage
# ("ein Agent macht das", "ein Agent geht die Karten durch", "ein Agent hat die Karten aktualisiert") braucht einen
# Beleg aus seiner Meldung bzw. dem Aktivitätslog. Nur für bekannte Namen (Teilnehmer, Agenten mit
# Meldungen, Fähigkeiten), weil deutsche Substantive auch groß beginnen. Verben des Sagens und
# Wollens, Anwesenheit und Pläne sind keine Tat.
_SAY_VERBS = {
    "sagt", "sagte", "meldet", "meldete", "fragt", "fragte", "schreibt", "schrieb", "möchte", "will", "wollte",
    "wartet", "kann", "könnte", "darf", "soll", "sollte", "muss", "wird", "würde", "braucht", "bittet",
    "says", "said", "asks", "asked", "writes", "wrote", "wants", "wanted", "waits", "can", "could", "should",
    "would", "needs", "may", "must",
}
_AND = {"und", "oder", "sowie", "and", "or"}
_OBJ_PREP = {"an", "to", "für", "for", "von", "from", "mit", "with", "bei", "über", "about", "zu"}
_NOT_VERB = {"mit", "nicht", "jetzt", "seit", "bereits", "erst", "bitte", "nichts", "selbst", "meist", "fast",
             "oft", "sonst", "weit", "zuerst", "zuletzt", "gut", "heut", "dort", "bis", "als", "von", "beim",
             "its", "this"}
_PRESENCE = re.compile(r"^(?:ist|sind|war|is|was)\s+(?:\w+\s+){0,2}(?:im\s+call|in\s+the\s+call|da|hier|online|"
                       r"verbunden|connected|here|beigetreten|joined|gegangen|left)\b", re.IGNORECASE)
_SAID_PART = re.compile(r"^(?:hat|has|had)\s+(?:\w+\s+){0,4}(?:gesagt|gefragt|gemeldet|geschrieben|gebeten|"
                        r"said|asked|reported|written|wrote)\b", re.IGNORECASE)


def _name_word(label: str) -> str:
    """Erstes Wort eines Labels ohne Präfixe wie "[R]" oder Emojis ("[R] 🧭 Nele · Chief" -> "Nele")."""
    for w in re.findall(r"[^\W\d_][\w-]*", label or ""):
        if len(w) >= 2 and w[0].isupper() and w.upper() != w:
            return w
    return ""


def known_names(log: EvidenceLog | None, people: list[str] | None = None,
                abilities: AbilityLog | None = None) -> set[str]:
    out = {_name_word(x) for x in people or ()}
    if log is not None:
        out |= {_name_word(a) for a, _t, _d in log._items if a}
    if abilities is not None:
        with contextlib.suppress(Exception):
            out |= {_name_word(x) for x in abilities.names()}
    return {x for x in out if x and x.casefold() not in _NOT_NAME}


def _is_object(before: list[str]) -> bool:
    """Steht der Name als Objekt hinter einer Präposition, ggf. in einer Namensreihe ("an Milan und")?
    Rückwärts nur über Namen (groß) und "und/oder"; ein Verb dazwischen beendet die Reihe."""
    for w in reversed(before[-8:]):
        lw = w.casefold()
        if lw in _OBJ_PREP:
            return True
        if lw in _AND or (w[:1].isupper() and lw not in _NOT_NAME):
            continue
        return False
    return False


# Ersatzsatz für einen Arbeitsstand ohne Beleg (unten in _check); outfilter erkennt ihn für Kanban-Ansagen
_STAND_LINE = re.compile(r"^(?:Einen Stand von .+ habe ich noch nicht\.|I don't have an update from .+ yet\.)$")


def says_done(sentence: str) -> bool:
    """Nennt der Satz eine Erledigung bzw. Zustellung (fertig, abgeschlossen, deployt, verteilt ...)?"""
    return bool(_CLAIM_WORD.search(sentence or ""))


def is_stand_line(text: str) -> bool:
    """Ist `text` genau der Stand-Ersatzsatz ("Einen Stand von X habe ich noch nicht.")?"""
    return bool(_STAND_LINE.match((text or "").strip()))


def working_claim(sentence: str, names: set[str] | None = None) -> str | None:
    """Name, dessen Arbeitsstand oder Tat der Satz behauptet (None = keine solche Behauptung)."""
    s = sentence.strip()
    if not s or s.endswith("?") or _PLAN.search(s):
        return None
    for m in WORKING.finditer(s):
        who = m.group("who") or m.group("who_en")
        if who and who.casefold() not in _NOT_NAME:
            return who
    for who in sorted(names or (), key=len, reverse=True):
        for m in re.finditer(r"\b" + re.escape(who) + r"\b(?=\s+(.{0,80}))", s):   # Lookahead: jedes Vorkommen
            before = re.findall(r"[^\W\d_]+", s[:m.start()])
            if _is_object(before):
                continue   # "an ein Agent weitergegeben", "an ein Agent und ein Agent verteilt": Objekt, kein Täter
            rest = m.group(1)
            verb = (re.match(r"[^\W\d_]+", rest) or [""])[0]
            v = verb.casefold()
            # direkt nach dem Namen ein finites Verb ("macht", "legt", "geht", "nimmt", "hat ... aktualisiert",
            # EN "updated", "creates"); Präpositionen, Adverbien und Nebensätze ("was der Router im
            # Browser macht") sind keine Tat-Aussage
            if not verb or verb[0].isupper() or v in _SAY_VERBS or v in _NOT_VERB:
                continue
            if _PRESENCE.match(rest) or _SAID_PART.match(rest):
                continue
            if not re.fullmatch(r"[a-zäöüß]+(?:t|en|ed|es|s)", v) and v not in ("hat", "has", "had"):
                continue
            return who
    return None


# Allgemeine Arbeitswörter: belegen nichts Bestimmtes ("Claude arbeitet gerade daran.")
_WORK_STEMS = {"arbei", "gerad", "daran", "schon", "berei", "macht", "dabei", "kümme", "kuemm", "worki",
               "alrea", "handl", "takin", "looki"}


def stems(text: str) -> set[str]:
    out = set()
    for w in _WORD.findall(text.casefold()):
        if w in _STOP or _CLAIM_WORD.fullmatch(w):
            continue
        out.add(w[:5])
    return out


def is_claim(sentence: str) -> bool:
    s = sentence.strip()
    if not s or s.endswith("?") or _PLAN.search(s):
        return False
    return bool(CLAIM.search(s))


class EvidenceLog:
    """Belege der Agenten im Call: Erledigt-Zeilen der Boards ("done") und Activity-Zeilen, je mit
    Agentenname. Der Raum bleibt maßgeblich, kein Zeitfenster und keine Obergrenze (Stille Caps
    10.11.: bei maxlen=300 fielen alte Belege still raus, echte Erledigt-Sätze galten dann als
    unbelegt). Ein Job ist ein Call, der Speicher endet mit ihm."""

    def __init__(self, maxlen: int | None = None) -> None:
        self._items: deque[tuple[str, str, bool]] = deque(maxlen=maxlen)   # (Agent, Text, ist_erledigt)
        self.last_agent: str | None = None
        self.on_text: Callable[[str, str], object] | None = None   # (Agent, Text): Fähigkeiten merken
        self._stand_only: set[tuple[str, str]] = set()   # (Agent, Text): belegt nur Arbeitsstand (Kanban)
        # Review #910: ohne Obergrenze war die Suche linear mit Stämmen je Aufruf (10 000 Belege = 90 ms je
        # Satz im Sprachweg). Jetzt: Dubletten-Set, Stämme beim Eintragen, Index Stamm -> Positionen, Autor -> Positionen.
        self._keys: set[tuple[str, str, bool]] = set()
        self._rows: list[tuple[str, str, bool, frozenset]] = []
        self._by_stem: dict[str, list[int]] = {}
        self._by_author: dict[str, list[int]] = {}

    def add(self, agent: str | None, text: object, *, done: bool = False, stand_only: bool = False) -> None:
        t = " ".join(str(text or "").split())
        if not t:
            return
        a = (agent or "").strip()
        if a:
            self.last_agent = a
            release_handed(a)   # X hat geantwortet bzw. Aktivität gemeldet: Weitergabe-Beleg verbraucht
            if callable(self.on_text):
                with contextlib.suppress(Exception):   # Merken stört nie die Belegprüfung
                    self.on_text(a, t)
        key = (a, t, done)
        if key in self._keys:
            return
        self._keys.add(key)
        self._items.append(key)
        st = frozenset(stems(t))
        i = len(self._rows)
        self._rows.append((a, t, done, st))
        for x in st:
            self._by_stem.setdefault(x, []).append(i)
        if a:
            self._by_author.setdefault(a.casefold(), []).append(i)
        if stand_only and not done:   # nur neue Zeilen: eine gleiche Activity-Zeile behält ihre Kraft
            self._stand_only.add((a, t))

    def add_board(self, agent: str | None, board: dict | None) -> None:
        if not isinstance(board, dict):
            return
        if board.get("doing"):
            self.add(agent, board["doing"])
        for d in board.get("done") or []:
            self.add(agent, d, done=True)

    def add_cards(self, items: object) -> None:
        """Erledigt-Karten (card_type done) aus decisions.Board.visible(): Titel und Kurzbericht des
        Absenders zählen als Beleg. Wiederholtes Aufrufen ist folgenlos (Duplikate fallen weg)."""
        for it in items or ():   # type: ignore[attr-defined]
            if getattr(it, "card_type", None) != "done" or getattr(it, "state", "") == "expired":
                continue
            who = getattr(it, "who", None)
            name = who() if callable(who) else getattr(it, "agent", None)
            text = " ".join(str(x) for x in (getattr(it, "question", None), getattr(it, "summary", None)) if x)
            self.add(str(name or "").strip() or None, text, done=True)

    def _candidates(self, want: set[str]) -> list[int]:
        """Positionen mit mindestens einem gemeinsamen Stamm, neueste zuerst."""
        idx: set[int] = set()
        for x in want:
            idx.update(self._by_stem.get(x, ()))
        return sorted(idx, reverse=True)

    def find_about(self, who: str, claim: str) -> str | None:
        """Beleg zum Arbeitsstand von `who`: Meldung von `who` selbst, oder eine Meldung, die `who`
        nennt und mit dem Satz einen Inhaltsstamm teilt. -> Quelle (Agent) | None."""
        w = who.casefold()
        want = stems(claim) - {w[:5]} - _WORK_STEMS
        # Kanban-Häppchen "übernommen/wartet" belegt nur den Arbeitsstand, nie ein "fertig/abgeschlossen"
        # (Review #942: "ein Agent arbeitet an X" belegte "ein Agent hat X abgeschlossen"); Activity-Zeilen wie bisher
        skip = self._stand_only if says_done(claim) else set()
        rows = self._rows
        mine: list[int] = []
        for acf, pos in self._by_author.items():   # Autoren sind wenige: Namensvarianten wie bisher
            if acf == w or acf.startswith(w) or _name_word(rows[pos[0]][0]).casefold() == w:
                mine.extend(pos)
        for i in sorted(mine, reverse=True):
            a, t, _d, st = rows[i]
            if (a, t) not in skip and (not want or st & want):
                return a
        pat = re.compile(r"\b" + re.escape(w) + r"\b")
        cand = self._candidates({w[:5]}) if w[:5] in self._by_stem else range(len(rows) - 1, -1, -1)
        for i in cand:
            a, t, _d, st = rows[i]
            if (a, t) in skip:
                continue
            if pat.search(t.casefold()) and (not want or st & want):
                return a or who
        return None

    def find(self, claim: str) -> str | None:
        """Agent, dessen Beleg zum Satz passt ("" = Beleg ohne Namen); None = kein Beleg."""
        want = stems(claim)
        if not want:   # "Das ist korrigiert.": nur die neueste Erledigt-Zeile
            for a, _t, done, _st in reversed(self._rows):
                if done:
                    return a
            return None
        for i in self._candidates(want):
            a, t, _d, _st = self._rows[i]
            if (a, t) not in self._stand_only:   # Kanban "übernommen" belegt kein "fertig"
                return a
        return None


def _fmt(sentence: str, repl: str) -> str:
    return repl + (" " if sentence.endswith((" ", "\n")) else "")


_CLAUSE = re.compile(r"\s*(?:,|;|\s-\s|\bund\b|\band\b)\s*", re.IGNORECASE)


def check(sentence: str, log: EvidenceLog, *, en: bool = False,
          abilities: AbilityLog | None = None, people: list[str] | None = None,
          humans: list[str] | None = None) -> tuple[str, str]:
    """Wie _check; dazu (Review #891): Menschen (Inhaber, Gäste) sind nie Täter-Aussagen, die einen
    Beleg brauchen ("Inhaber hat entschieden: A", "Inhaber hat die Karte angelegt"); und in einem
    gemischten Satz fällt nur der unbelegte Teil weg ("an Milan weitergegeben, Milan macht das" ->
    die Weitergabe bleibt). Art "partial": ein Teil ersetzt."""
    core = sentence.strip()
    hn = {_name_word(h).casefold() for h in humans or ()} - {""}
    if hn and core:
        first = (re.findall(r"[^\W\d_][\w-]*", core) or [""])[0].casefold()
        if first in hn and not core.endswith("?"):
            return sentence, "ok"   # Mensch als Subjekt: sein Tun hat er selbst gesagt bzw. geklickt
    ppl = [p for p in people or () if _name_word(p).casefold() not in hn] if people is not None else None
    out, kind = _check(sentence, log, en=en, abilities=abilities, people=ppl)
    if kind != "unbacked" or not core:
        return out, kind
    parts = [x for x in _CLAUSE.split(core.rstrip(".!")) if x and x.strip()]
    # nur echte Teilsätze (je >= 3 Wörter), keine Aufzählungen ("an ein Agent und ein Agent")
    if len(parts) < 2 or any(len(x.split()) < 3 for x in parts):
        return out, kind
    kept = []
    prev_ok = True
    for part in parts:
        p = part.strip()
        _o, k = _check(p + ".", log, en=en, abilities=abilities, people=ppl)
        ok = k == "ok"
        if p[:1].islower() and not prev_ok:
            ok = False   # Teilsatz ohne eigenes Subjekt ("... und geht die Karten durch") erbt den vorigen
        if ok:
            kept.append(p)
        prev_ok = ok
    if not kept or len(kept) == len(parts):
        return out, kind
    text = ", ".join(kept)
    text = text[0].upper() + text[1:] + "."
    return sentence.replace(core, text, 1), "partial"


def _check(sentence: str, log: EvidenceLog, *, en: bool = False,
           abilities: AbilityLog | None = None, people: list[str] | None = None) -> tuple[str, str]:
    """-> (Text, Art): Art "ok" (unverändert), "sourced" (Quelle ergänzt), "unbacked" (ersetzt),
    "refusal" (Zugriffsabsage ohne Board-Beleg durch Nachfragen ersetzt), "cause" (Ursache ohne Beleg
    durch Nachfragen ersetzt), "name" (Delta nennt einen Teilnehmer, den es nicht gibt: Name ersetzt oder Satz fällt weg),
    "ability" (Zugriffsabsage oder unmögliche eigene Handlung zu einer gemerkten Fähigkeit: ersetzt durch die
    Fähigkeit mit Quelle, abilities.py), "promise" (Zusage über eigenes künftiges Verhalten, Satz fällt weg)."""
    core = sentence.strip()
    if core and not core.endswith("?") and ACCESS_REFUSAL.search(core.replace("\u2019", "'")):
        if abilities is not None and len(abilities):
            if abilities.names_in(core):
                return sentence, "ok"   # Delta nennt den Fähigkeitsträger selbst ("das macht der Router")
            hit = abilities.match(core)
            if hit is not None:
                return _fmt(sentence, abilities.sentence(hit, en=en)), "ability"
        agent = log.find(core)
        if agent:   # Antwort steht schon auf dem Board eines Agenten: mit Quelle sagen
            if _SOURCED.search(core):
                return sentence, "ok"
            lead = f"According to {agent}: " if en else f"Laut {agent}: "
            return sentence.replace(core, lead + core, 1), "sourced"
        who = log.last_agent
        repl = (f"I'll ask {who or 'the router'}." if en
                else f"Das frage ich bei {who or 'dem Router'} nach.")
        return _fmt(sentence, repl), "refusal"
    if core and not core.endswith("?") and OWN_ACTION.search(core.replace("\u2019", "'")) \
            and not _NOT_OWN.search(core) and not (abilities is not None and abilities.names_in(core)):
        hit = abilities.match(core) if abilities is not None and len(abilities) else None
        if hit is not None:
            repl = (f"I can't do that myself, {hit['who']} does that." if en
                    else f"Das kann ich selbst nicht, das macht {hit['who']}.")
            return _fmt(sentence, repl), "ability"
        who = log.last_agent
        repl = (f"I'll ask {who or 'the router'}." if en else f"Das frage ich bei {who or 'dem Router'} nach.")
        return _fmt(sentence, repl), "refusal"
    if core and people is not None:
        known = [x.casefold() for x in people] + (sorted(abilities.names()) if abilities is not None else [])
        bad = [m for m in _VENDORS.finditer(core) if not any(m.group(0).casefold() in k for k in known)]
        if bad:
            hit = abilities.match(core) if abilities is not None and len(abilities) else None
            if hit is None:
                return "", "name"
            out = core
            for m in reversed(bad):
                out = out[:m.start()] + hit["who"] + out[m.end():]
            return sentence.replace(core, out, 1), "name"
    if core and not core.endswith("?") and PROMISE.search(core.replace("\u2019", "'")):
        return "", "promise"   # nie belegbar: Satz fällt weg
    if core and not core.endswith("?") and CAUSE.search(core.replace("\u2019", "'")):
        agent = log.find(core)
        if agent:
            if _SOURCED.search(core):
                return sentence, "ok"
            lead = f"According to {agent}: " if en else f"Laut {agent}: "
            return sentence.replace(core, lead + core, 1), "sourced"
        if agent is None:
            who = log.last_agent
            repl = (f"I don't know the cause, I'll ask {who or 'the router'}." if en
                    else f"Die Ursache kenne ich nicht, das frage ich bei {who or 'dem Router'} nach.")
            return _fmt(sentence, repl), "cause"
        return sentence, "ok"   # Beleg ohne Namen
    who_works = working_claim(core, known_names(log, people, abilities))
    if who_works is not None and not _SOURCED.search(core):
        # eine Weitergabe an <who> belegt nur die Zustellung, nie dass <who> es tut (Produktentscheidung 09.11.)
        src = log.find_about(who_works, core)
        if src is None:
            repl = (f"I don't have an update from {who_works} yet." if en
                    else f"Einen Stand von {who_works} habe ich noch nicht.")
            return _fmt(sentence, repl), "unbacked"
        if _name_word(src).casefold() != who_works.casefold() and src.casefold() != who_works.casefold():
            # meldet ein anderer: dessen Name als Quelle
            lead = f"According to {src}: " if en else f"Laut {src}: "
            return sentence.replace(core, lead + core, 1), "sourced"
    if not is_claim(core):
        return sentence, "ok"
    if DELIVERY.search(core):
        if handed_in(core):
            return sentence, "ok"   # Delta hat genau dorthin gerade selbst weitergegeben
        if _FIRST.search(core):   # Delta verteilt nie selbst; fremde Belege machen "ich" nicht wahr
            return _fmt(sentence, NOT_HANDED_EN if en else NOT_HANDED_DE), "unbacked"
    agent = log.find(core)
    if agent is None:
        # Nie eine Weitergabe behaupten, die es nicht gab (Team 09.11.); echt weitergeben macht
        # der Ausgabefilter vorher (refusal_handoff), sonst dieser Satz.
        if DELIVERY.search(core):   # Zustellung ohne Tool-Beleg: ehrlich sagen, dass sie fehlt (Team 09.11.)
            return _fmt(sentence, NOT_HANDED_EN if en else NOT_HANDED_DE), "unbacked"
        repl = "I have no confirmation of that yet." if en else "Dafür habe ich noch keine Bestätigung."
        return _fmt(sentence, repl), "unbacked"
    if agent and not _SOURCED.search(core):
        lead = f"According to {agent}: " if en else f"Laut {agent}: "
        return sentence.replace(core, lead + core, 1), "sourced"
    return sentence, "ok"
