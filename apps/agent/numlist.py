"""Nummernlisten-Sperre (Live-Bug 21.10.2026, Raum vivid-ivory-spark-JSZ3, Inhaber: "Vorlesen von
Liste von dreiundzwanzig Zahlen ist kompletter Müll."). Delta las die Nummern der offenen
Entscheidungen vor ("Offen sind 2, 3, 4, 5, 6, 7, 8, 9, 10, 12,"). Die Regel im Kern bittet
das Modell, das nie zu tun; entscheiden muss Code (Kein Modellurteil als Gate):

speaks_number_list(text) ist wahr, wenn `text`
  1. eine Aufzählung von mindestens LIST_MIN (4) Zahlen enthält: Ziffern oder Zahlwörter (DE/EN),
     nur durch Komma, Semikolon, Schrägstrich, "und"/"oder"/"and"/"or" oder ein Etikett
     ("Frage", "Nummer", "PR", "#") getrennt; auch abgebrochen mit Komma am Ende, oder
  2. eine ID enthält: Hex-/Buchstaben-Ziffern-Folge ab 7 Zeichen mit mindestens 2 Ziffern
     (d1a2b3c4d), Präfix-ID (acc_..., usr_...) oder UUID.

Einzelzahlen und normale Sätze bleiben ("Frage fünf ist offen", "bis achttausend Tokens kaum
langsamer", "zwei offene Fragen", "am 21.10.2026 um 12:12 Uhr").

P1, Produktentscheidung 22.10.2026 (zum 3./4. Mal "Delta liest wieder Zahlenlisten vor"): keine Zahlenlisten,
Tabellen oder Aufzählungen mit Zahlen. Erklären in mehreren Sätzen bleibt erlaubt, nur die Liste
selbst wird ersetzt (Korrektur Produktentscheidung 22.10.). Zusätzlich wahr:
  3. ein Satz reiht mehr als SENTENCE_MAX (2) Zahlen per Komma bzw. "und" auf ("0,43 Euro, 0,23
     Euro und 0,20 Euro"); ein erklärender Satz mit Zahlen bleibt. Datum, Uhrzeit, Jahr am Datum und
     Versionen zählen nicht ("am 22. Oktober 2026 um 14:30 Uhr"), "60,61,63" sind drei Zahlen,
     "0,43" ist eine; englisch "one" zählt nur in einer Reihe (sonst Pronomen),
  4. Tabellen: zwei Pipes oder ein Tab plus eine Ziffer,
  5. nummerierte Aufzählung ("1. ... 2. ...", auch ein einzelner Punkt "2. Kosten ...") bzw.
     Ordinal-Aufzählung ("erstens ... zweitens", "first ... second") mit mindestens einer Zahl.
speakable(text) macht daraus die Kurzform für feste Sätze: Sätze ohne Liste bleiben, die erste
Liste wird zu "Details auf der Karte.", weitere fallen weg.
"""

from __future__ import annotations

import re

from . import lang as call_lang

LIST_MIN = 3
SENTENCE_MAX = 2   # mehr Zahlen, per Komma/"und" angereiht, sind eine Werte-Liste

NUMLIST_LINE = "Details auf der Karte."
NUMLIST_LINE_EN = "The details are on the card."
# Text eines Agenten (operator.say, Merkliste, Board-Stand): Details liegen beim Agenten
AGENT_LINE = "Details stehen beim Agenten."
AGENT_LINE_EN = "The details are with the agent."


def numlist_line() -> str:
    """Fester Ersatzsatz für eine verworfene Nummernliste."""
    return call_lang.pick(NUMLIST_LINE, NUMLIST_LINE_EN)


def agent_line() -> str:
    """Ersatzsatz für eine Zahlenliste im Text eines Agenten (P1 23.10.)."""
    return call_lang.pick(AGENT_LINE, AGENT_LINE_EN)


_DE_PARTS = (r"null|eins|ein|zwei|drei|vier|fünf|fuenf|sechs|sech|sieben|sieb|acht|neun|zehn|elf|"
             r"zwölf|zwoelf|zwanzig|dreißig|dreissig|vierzig|fünfzig|fuenfzig|sechzig|siebzig|achtzig|"
             r"neunzig|hundert|tausend|zehn|und")
_DE_NUM = re.compile(r"(?:" + _DE_PARTS + r")+")
_EN_NUM = re.compile(
    r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|"
    r"ninety|hundred|thousand")
_NOT_NUM = {"ein", "und", "sech", "sieb"}

# Wörter, die zwischen zwei Zahlen einer Aufzählung stehen dürfen (Trenner und Etiketten)
_GAP_WORDS = {
    "und", "oder", "sowie", "and", "or", "plus", "nr", "nummer", "nummern", "number", "numbers",
    "frage", "fragen", "question", "questions", "pr", "prs", "issue", "issues", "punkt", "item",
    "entscheidung", "entscheidungen", "decision", "decisions", "auch", "also", "dann", "then",
}
_TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+|[^\w\s]", re.UNICODE)
_MULTI_COMMA = re.compile(r"\d+(?:,\d+){2,}")   # "60,61,63": drei Nummern, "0,43" bleibt eine Zahl
_GAP_PUNCT = {",", ";", "/", "&", "+", "#", "-", "–"}

_ID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"   # UUID
    r"|\b[a-z]{2,6}_[a-z0-9]{4,}\b"                                       # acc_..., usr_...
    r"|\b(?=[a-z0-9]*\d[a-z0-9]*\d)(?=[a-z0-9]*[a-z])[a-z0-9]{7,}\b",     # d1a2b3c4d, 4f3a9c2
    re.IGNORECASE)


def _is_num_word(tok: str) -> bool:
    t = tok.casefold()
    if t in _NOT_NUM:
        return False
    return bool(_DE_NUM.fullmatch(t) or _EN_NUM.fullmatch(t))


def _kind(tok: str) -> str:
    if tok[0].isdigit():
        return "d"
    if _is_num_word(tok):
        return "w"
    return ""


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok[0].isdigit() and m.start() and text[m.start() - 1].isalpha():
            out.append("x")   # Ziffer im Namen ("dev2", "L8US"): keine Zahl
            continue
        if _MULTI_COMMA.fullmatch(tok):
            for part in tok.split(","):
                out.extend((part, ","))
            out.pop()
        else:
            out.append(tok)
    return out


def longest_number_run(text: str) -> int:
    """Längste Aufzählung von Zahlen in `text` (Zahlwort-Folgen ohne Trenner zählen als eine Zahl,
    "twenty three" / "one hundred twenty")."""
    best = run = 0
    gap: list[str] = []
    prev = ""
    for tok in _tokens(text or ""):
        k = _kind(tok)
        if k:
            if run and not gap and k == "w" and prev == "w":
                continue   # "twenty three": eine Zahl
            words = [g for g in gap if g not in _GAP_PUNCT]
            ok = run and len(words) <= 2 and all(w.casefold() in _GAP_WORDS for w in words) and (
                gap or k == "d" and prev == "d")
            run = run + 1 if ok else 1
            best = max(best, run)
            gap, prev = [], k
            continue
        gap.append(tok)
        if len(gap) > 4:
            run, gap, prev = 0, [], ""
    return best


def has_id(text: str) -> bool:
    """Steht eine ID im Text (Hex/Buchstaben-Ziffern ab 7 Zeichen, acc_..., UUID)?"""
    return bool(text) and bool(_ID.search(text))


_MONTHS = (r"(?:Januar|Jänner|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|November|"
           r"Dezember|January|February|March|May|June|July|October|December|Jan|Feb|Mär|Mar|Apr|Jun|"
           r"Jul|Aug|Sept?|Okt|Oct|Nov|Dez|Dec)\.?")
# Datum, Uhrzeit, Version zählen nicht als Zahl im Satz (Einzelwerte bleiben sprechbar)
_DATETIME = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"                                              # 2026-10-22
    r"|\b\d{1,2}\.\d{1,2}\.(?:\d{2,4})?"                                   # 22.10.2026, 22.10.
    r"|\bv?\d+\.\d+\.\d+\b"                                               # Version 0.21.3
    r"|\b\d{1,2}\.?\s+" + _MONTHS + r"(?:\s+\d{4})?"                       # 22. Oktober 2026
    r"|\b" + _MONTHS + r"\s+\d{1,2}(?:st|nd|rd|th)?\b,?(?:\s+\d{4})?"        # October 22, 2026
    r"|\b\d{1,2}:\d{2}(?:\s*(?:Uhr|h|am|pm|a\.m\.|p\.m\.))?"                # 14:30 Uhr, 2:30 pm
    r"|\b\d{1,2}\.\d{2}\s*(?:Uhr|h|am|pm)\b"                                 # 14.30 Uhr (nicht 0.43)
    r"|\b\S+\s+Uhr\b|\bum\s+\S+"                                            # 3 Uhr, um 5, um fünf
    r"|\b\d{1,2}\s*(?:am|pm|o'clock)\b",
    re.IGNORECASE)
# Satzende; nicht nach einer allein stehenden ein-/zweistelligen Zahl ("1. Punkt", "22. Oktober")
_SENT_SPLIT = re.compile(r"(?<!\s)(?<!\s\d)(?<!^\d)(?<!\s\d\d)(?<!^\d\d)[.!?…]+[\"'»«)\]]*\s+|\n+")
# Aufzählungsmarke "1." / "2)" am Anfang bzw. nach Satzzeichen (nicht "am 3. Tag", kein Datum)
_ENUM = re.compile(r"(?:^|[:;,.!?]\s+|\n\s*)\d{1,2}[.)]\s+(?!" + _MONTHS + r")(?=[^\W\d_])", re.IGNORECASE)
_ORDINAL = re.compile(r"\b(?:erstens|zweitens|drittens|viertens|fünftens|fuenftens|firstly|secondly|thirdly|"
                      r"first|second|third|fourth)\b", re.IGNORECASE)
_DIGIT = re.compile(r"\d")


def _sentences(text: str) -> list[str]:
    """Sätze mit Satzzeichen; kein Schnitt nach "1." bzw. "22." ("1. Punkt", "22. Oktober")."""
    out, start = [], 0
    for m in _SENT_SPLIT.finditer(text):
        out.append(text[start:m.end()].strip())
        start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


_LIST_GAP = {",", ";", "und", "oder", "sowie", "and", "or"}


def _scan(sentence: str) -> tuple[int, int]:
    """(Zahlen, Listen-Trenner zwischen Zahlen) in einem Satz ohne Datum, Uhrzeit und Versionen;
    Zahlwort-Folgen zählen einmal, englisch "one" nicht (Pronomen: "that one", "the next one")."""
    n = seps = 0
    prev = ""
    sep = False
    for tok in _tokens(_DATETIME.sub(" ", sentence)):
        k = _kind(tok)
        if not k or tok.casefold() == "one":
            prev = ""
            if n and tok.casefold() in _LIST_GAP:
                sep = True
            continue
        if not (k == "w" and prev == "w"):
            n += 1
            seps += int(sep and n > 1)
            sep = False
        prev = k
    return n, seps


def numbers_in_sentence(sentence: str) -> int:
    return _scan(sentence)[0]


def lists_values(sentence: str) -> bool:
    """Aufzählung von Werten: mehr als SENTENCE_MAX Zahlen, mindestens zwei davon per Komma bzw.
    "und" angereiht ("0,43 Euro, 0,23 Euro und 0,20 Euro"). Ein erklärender Satz mit Zahlen
    ("3 von 5 Tests repariert, 2 fehlen noch") ist keine Liste und bleibt (Produktentscheidung 22.10.)."""
    n, seps = _scan(sentence)
    return n > SENTENCE_MAX and seps >= 2


def _is_table(text: str) -> bool:
    return bool(_DIGIT.search(text)) and (text.count("|") >= 2 or "\t" in text)


_ENUM_START = re.compile(r"^\s*\d{1,2}[.)]\s+(?!" + _MONTHS + r")(?=[^\W\d_])", re.IGNORECASE)
_ORDINAL_START = re.compile(r"^\s*(?:erstens|zweitens|drittens|firstly|secondly|thirdly)\b", re.IGNORECASE)


def _is_enumeration(text: str) -> bool:
    # Satz beginnt mit "1." / "2)" (Punkt einer nummerierten Liste; der Satzfilter liefert die
    # Punkte einzeln) bzw. mit "erstens ..." plus Zahl
    if _ENUM_START.match(text):
        return True
    if _ORDINAL_START.match(text) and numbers_in_sentence(_ORDINAL.sub(" ", text)):
        return True
    if len(_ENUM.findall(text)) >= 2:
        return True
    if len(_ORDINAL.findall(text)) >= 2:
        rest = _ORDINAL.sub(" ", _DATETIME.sub(" ", text))
        return any(_kind(t) for t in _tokens(rest) if t.casefold() != "one")
    return False


def speaks_number_list(text: str | None) -> bool:
    """Liest `text` eine Nummernliste, eine Zahlenkolonne, eine Tabelle, eine Aufzählung mit Zahlen,
    mehr als zwei Zahlen in einem Satz oder eine ID vor? Deterministisch."""
    if not text:
        return False
    if has_id(text) or longest_number_run(text) >= LIST_MIN or _is_table(text) or _is_enumeration(text):
        return True
    return any(lists_values(s) for s in _sentences(text))


def speakable(text: str | None, line: str | None = None) -> str:
    """Kurzform für einen festen Satz (Bestätigung, Merkliste, Karte vorlesen): Sätze ohne Liste
    bleiben, die erste Liste wird zu "Details auf der Karte." (bzw. `line`, z. B. agent_line()
    für Agententexte), jede weitere fällt weg. Der Kontext bleibt unberührt, nur das Sprechen
    ist kurz."""
    if not text or not speaks_number_list(text):
        return text or ""
    out: list[str] = []
    said = False
    for part in _sentences(text):
        part = part.strip()
        if not part:
            continue
        if speaks_number_list(part):
            if not said:
                out.append(line or numlist_line())
                said = True
            continue
        out.append(part)
    return " ".join(out) if out else (line or numlist_line())


def speakable_agent(text: str | None) -> str:
    """speakable() für Texte eines Agenten (operator.say von Router/Helfer, Merkliste, Board-Stand):
    P1 Produktentscheidung 23.10.2026, Raum lucid-vivid-nova-Z3WT, "in keinem Fall Zahlenlisten hören". Nur die
    Liste wird "Details stehen beim Agenten.", der Rest bleibt wörtlich."""
    return speakable(text, agent_line())
