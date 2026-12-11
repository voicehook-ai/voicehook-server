"""Stopp-Absicht im Nutzer-Turn (Produktentscheidung 07.10.2026: "Die eingereihten Nachrichten laufen
immer weiter, auch wenn man sagt erledigt").

Deterministisch, kein LLM-Urteil: `stop_intent(text)` liefert
- "short": der Turn IST ein Stopp ("erledigt", "ok danke", "das reicht", "hör auf"),
- "lead":  längerer Turn, der mit einem Stopp beginnt ("Erledigt, wir machen morgen weiter"),
- None:    kein Stopp (auch Fragen: "Ist das erledigt?", Verneinung: "nicht aufhören").

Zwei Stufen von Signalen:
- STARK (erledigt, stopp, hör auf, schon gut, ok danke, that's enough, ...) zählt überall
  im kurzen Turn (<= 6 Wörter) bzw. im Kopf eines langen Turns.
- SCHWACH (passt, reicht, genug, ist gut, nicht mehr, done, enough, halt) zählt nur, wenn
  der Rest des Teilsatzes Füllwörter sind ("das reicht jetzt"), nicht in "Das passt zu
  meinem Plan" oder "Wir haben genug Zeit".
"""

from __future__ import annotations

import re

SHORT_WORDS = 6  # kurzer Turn: bis zu so vielen Wörtern

# Mehrwort-Signale als Wortfolgen (normalisiert, Apostroph "'" bleibt im Wort)
_STRONG_PHRASES: tuple[tuple[str, ...], ...] = (
    ("schon", "gut"), ("danke", "reicht"), ("alles", "klar", "danke"), ("ok", "danke"),
    ("okay", "danke"), ("that's", "enough"), ("thats", "enough"), ("stop", "it"),
    ("das", "wars"), ("das", "war's"), ("that's", "it"), ("thats", "it"),
    # Englisch (Call-Sprache en)
    ("that's", "all"), ("thats", "all"), ("never", "mind"), ("nevermind",), ("ok", "thanks"),
    ("okay", "thanks"), ("all", "good", "thanks"), ("that", "will", "do"), ("that'll", "do"),
    ("shut", "up"), ("be", "quiet"), ("stop", "talking"), ("i'm", "good"), ("we're", "good"),
)
_STRONG_WORDS = frozenset({
    "erledigt", "stopp", "stop", "stoppen", "aufhören", "aufhoeren", "ruhe",
})
_WEAK_PHRASES: tuple[tuple[str, ...], ...] = (("ist", "gut"), ("nicht", "mehr"))
_WEAK_WORDS = frozenset({"passt", "reicht", "genug", "genügt", "done", "enough", "halt",
                         "fine", "finished"})

# Füllwörter: dürfen neben einem schwachen Signal stehen ("ok, das reicht jetzt, danke")
_FILLER = frozenset({
    "ok", "okay", "okey", "oke", "ja", "jo", "jap", "jup", "gut", "na", "also", "so", "nee",
    "nein", "hey", "ähm", "äh", "ah", "hm", "hmm", "danke", "dankeschön", "bitte", "jetzt",
    "mal", "schon", "dann", "das", "es", "ist", "wirklich", "echt", "auch", "alles", "klar",
    "mir", "uns", "dir", "erstmal", "fürs", "erste", "für", "heute", "genau", "super", "prima",
    "perfekt", "toll", "wunderbar", "vielen", "dank", "du", "ihr", "kannst", "könnt", "sein",
    "lassen", "brauch", "brauche", "brauchen", "nötig", "wichtig", "relevant", "soweit",
    "yes", "yeah", "yep", "alright", "well", "oh", "thanks", "thank", "you", "please", "now",
    "it", "that", "that's", "thats", "i'm", "im", "we're", "all", "great", "cool", "fine",
    "for", "today", "is", "this", "delta", "ich", "wir",
})
_NEGATION = frozenset({"nicht", "not", "don't", "dont", "kein", "keine", "nie", "never", "no"})
# Satzanfang einer Frage (auch ohne "?": STT setzt es nicht immer)
_QUESTION_START = frozenset({
    "ist", "sind", "bist", "hast", "hat", "habt", "haben", "wird", "werden", "war", "waren",
    "was", "wie", "wo", "wann", "warum", "wieso", "weshalb", "wer", "welche", "welcher",
    "welches", "soll", "sollen", "sollte", "darf", "muss", "müssen", "gibt", "is", "are",
    "were", "did", "do", "does", "have", "has", "should", "what", "how", "why", "when",
    "where", "who", "which",
})
# höfliche Bitte: "Kannst du aufhören?" ist ein Stopp, auch mit Fragezeichen
_MODAL = frozenset({"kannst", "könnt", "kann", "können", "könntest", "könntet", "würdest",
                    "würdet", "can", "could", "would", "will"})
_STOP_VERBS = frozenset({"aufhören", "aufhoeren", "stop", "stopp", "stoppen", "ruhe", "auf"})
_LEAD_FILLER = frozenset({"ok", "okay", "okey", "oke", "ja", "jo", "na", "also", "so", "nee",
                          "nein", "hey", "ähm", "äh", "ah", "hm", "hmm", "gut", "yes",
                          "yeah", "alright", "well", "oh", "delta"})
# "Passt das so?", "Reicht das?" ohne Fragezeichen: Verb vorn + Pronomen = Frage
_VERB_QUESTION = (frozenset({"passt", "reicht", "genügt"}),
                  frozenset({"das", "es", "dir", "euch", "ihnen", "so", "that", "it"}))

_WORD = re.compile(r"[\wäöüß']+", re.UNICODE)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("’", "'").replace("`", "'"))


def _find(words: list[str], phrase: tuple[str, ...]) -> int:
    n = len(phrase)
    for i in range(len(words) - n + 1):
        if tuple(words[i:i + n]) == phrase:
            return i
    return -1


def _signals(words: list[str]) -> tuple[bool, list[int]]:
    """(starkes Signal da?, Positionen aller Signal-Wörter). "hör/hört ... auf" = stark."""
    strong, used = False, []
    for ph in _STRONG_PHRASES:
        i = _find(words, ph)
        if i >= 0:
            strong = True
            used += range(i, i + len(ph))
    for i, w in enumerate(words):
        if w in _STRONG_WORDS:
            strong = True
            used.append(i)
        if w in ("hör", "hört", "hören", "hoer", "hoert") and "auf" in words[i + 1:]:
            strong = True
            used += [i, i + 1 + words[i + 1:].index("auf")]
    for ph in _WEAK_PHRASES:
        i = _find(words, ph)
        # "Das ist gut" lobt, "Ist gut" stoppt
        if i >= 0 and not (ph == ("ist", "gut") and i > 0 and words[i - 1] in ("das", "es")):
            used += range(i, i + len(ph))
    used += [i for i, w in enumerate(words) if w in _WEAK_WORDS]
    return strong, sorted(set(used))


def _clause_stop(text: str) -> bool:
    """Ist dieser (kurze) Teil ein Stopp? Fragen und Verneinungen nie."""
    words = _words(text)
    if not words:
        return False
    k = 0
    while k < len(words) and words[k] in _LEAD_FILLER:
        k += 1
    head = words[k:]
    if not head:
        return False
    request = head[0] in _MODAL and any(w in _STOP_VERBS for w in head)
    if text.rstrip().endswith("?") and not request:
        return False
    strong, used = _signals(words)
    if not used:
        return False
    # Verneinung ("nicht aufhören", "noch nicht erledigt"); "nicht mehr" ist selbst Signal
    rest = list(words)
    i = _find(rest, ("nicht", "mehr"))
    while i >= 0:
        del rest[i:i + 2]
        i = _find(rest, ("nicht", "mehr"))
    i = _find(rest, ("never", "mind"))  # "never mind" ist selbst ein Stopp
    if i >= 0:
        del rest[i:i + 2]
    if any(w in _NEGATION for w in rest):
        return False
    starts_with_ist_gut = head[:2] == ["ist", "gut"]
    if head[0] in _QUESTION_START and not starts_with_ist_gut and not request:
        return False
    verbs, pron = _VERB_QUESTION
    if len(head) > 1 and head[0] in verbs and head[1] in pron:
        return False
    if strong:
        return True
    # nur schwache Signale: alles andere müssen Füllwörter sein
    return all(w in _FILLER for j, w in enumerate(words) if j not in used)


def stop_intent(text: str | None) -> str | None:
    """"short" | "lead" | None, siehe Moduldoc."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    words = _words(text)
    if not words:
        return None
    if len(words) <= SHORT_WORDS:
        return "short" if _clause_stop(text) else None
    _strong, used = _signals(words)
    # A) langer Turn nur aus Signal + Füllwörtern ("Okay, alles klar, danke, das reicht jetzt")
    if used and all(w in _FILLER for j, w in enumerate(words) if j not in used):
        return "short" if _clause_stop(text) else None
    # B) Kopf = führende Teilsätze aus Füllwörtern + der erste echte Teilsatz
    #    ("Erledigt, wir machen morgen weiter"); der Rest darf alles sein
    pieces = re.findall(r"[^,.;:!?\-–—]+[,.;:!?\-–—]*", text)
    head = ""
    for n, p in enumerate(pieces):
        head += p
        if n + 1 < len(pieces):
            content = [w for w in _words(head) if w not in _FILLER]
            if len(content) <= SHORT_WORDS and _clause_stop(head.rstrip(",;:-–— ")):
                return "lead"
        if not all(w in _FILLER for w in _words(p)):
            break
    # C) ohne Satzzeichen: starkes Signal ganz vorn ("erledigt danke wir machen morgen weiter")
    k = 0
    while k < len(words) and words[k] in _LEAD_FILLER:
        k += 1
    first = words[k:k + 2]
    if first and (first[0] in _STRONG_WORDS - {"ruhe"} or first in (["hör", "auf"],
                                                                   ["schon", "gut"])):
        return None if any(w in _NEGATION for w in words[k:k + 4]) else "lead"
    return None


# Reine Füllwörter/Rückmeldungen (enger als _FILLER, das neben einem Stopp-Signal steht:
# "Kannst du das?" ist dort Füllmaterial, hier eine echte Frage)
_PURE_FILLER = frozenset({
    "ähm", "äh", "ah", "aha", "ach", "achso", "hm", "hmm", "mhm", "mh", "ja", "jo", "jap",
    "jup", "ok", "okay", "okey", "oke", "na", "also", "so", "gut", "genau", "danke",
    "dankeschön", "super", "prima", "perfekt", "toll", "cool", "klar", "alles", "nee", "nein",
    "schön", "verstehe", "verstanden", "aso", "yes", "yeah", "yep", "yup", "alright", "well",
    "oh", "uh", "um", "thanks", "great", "fine", "sure", "right", "delta",
})


def is_filler(text: str | None) -> bool:
    """Nur Füllwörter ("ähm", "ja okay", "hm, gut", leer): kein Anlass für einen Wartesatz
    (outfilter.py). Deterministisch, keine Modellentscheidung."""
    if not isinstance(text, str):
        return True
    return all(w in _PURE_FILLER for w in _words(text))


# Barge-in (Produktentscheidung 21.10.2026): Stoppwörter brechen laufende Ansagen sofort ab, auch von
# fremder Stimme und in der Einlernphase des Hauptsprecher-Filters (relay.barge_verdict, speaker.py).
BARGE_STOP_MAX_WORDS = 4    # Stoppwort zählt nur in kurzen Äußerungen ("im Moment regnet es" nicht)
_BARGE_STOP_LEAD = frozenset({"äh", "ähm", "hm", "ok", "okay", "nee", "nein", "no", "hey", "oh",
                              "delta", "bitte", "please", "ja", "also", "so"})
_BARGE_STOPS: tuple[tuple[str, ...], ...] = (
    ("stopp",), ("stop",), ("halt",), ("moment",), ("warte",), ("wart",), ("hör", "auf"),
    ("hoer", "auf"), ("wait",), ("hold", "on"),
)


def is_barge_stop(text: str) -> bool:
    """Kurze Äußerung, die mit einem Stoppwort beginnt ("Stopp", "warte mal", "hold on");
    davor nur Füllwörter/Anrede. Wirkt immer, auch von fremder Stimme und beim Einlernen."""
    w = _words(text)
    if not w or len(w) > BARGE_STOP_MAX_WORDS:
        return False
    i = 0
    while i < len(w) and w[i] in _BARGE_STOP_LEAD:
        i += 1
    return any(tuple(w[i:i + len(p)]) == p for p in _BARGE_STOPS)
