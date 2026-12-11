"""Deutsche Textnormalisierung vor der Synthese mit der eigenen Stimme (selfhost_tts.py).

Google Chirp3-HD liest Zahlen, Datum, Uhrzeit und Beträge selbst richtig. Das selbst
gehostete Modell nicht immer ("29." als "neunundzwanzig Punkt"), darum schreiben wir sie vor
der Synthese aus: Uhrzeit ("14 Uhr", "9:30 Uhr"), Datum ("29. Oktober", "3.11.2026"),
Beträge ("1.250 Euro", "12,50 €"), Prozent, Dezimalzahlen, Ordinalzahlen ("der 2. Versuch"),
Tausenderpunkte und übrige Ganzzahlen. Nur für den Selfhost-Pfad, Google bekommt den Text
unverändert. Reine Funktion, kein Logging.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from num2words import num2words

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember")
_MONTH_RE = "|".join(MONTHS + ("Jänner",))
# Nach diesen Wörtern steht die Ordinalzahl im Nominativ ("der neunundzwanzigste"), sonst ist
# Dativ/Akkusativ ("am neunundzwanzigsten", "den zweiten") im Sprechalltag der Normalfall.
_NOMINATIVE = {"der", "die", "das", "ein", "eine"}
_ORD_TRIGGER = {"der", "die", "das", "dem", "den", "am", "im", "zum", "zur", "vom", "beim",
                "ab", "bis", "seit"}


def card(n: int) -> str:
    return num2words(n, lang="de")


def ordinal(n: int, prev_word: str = "") -> str:
    base = num2words(n, lang="de", to="ordinal")  # "neunundzwanzigste"
    return base if prev_word.lower() in _NOMINATIVE else base + "n"


def _year(y: int) -> str:
    return num2words(y, lang="de", to="year")


def _int(s: str) -> int:
    return int(s.replace(".", ""))


def _prev_word(text: str, pos: int) -> str:
    m = re.search(r"(\w+)\W*$", text[:pos])
    return m.group(1) if m else ""


def _sub(pattern: str, fn: Callable[[re.Match, str], str], text: str) -> str:
    out, last = [], 0
    for m in re.finditer(pattern, text):
        out.append(text[last:m.start()])
        out.append(fn(m, text))
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def _dmy(m: re.Match, s: str) -> str:
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (1 <= d <= 31 and 1 <= mo <= 12):
        return m.group(0)
    r = f"{ordinal(d, _prev_word(s, m.start()))} {MONTHS[mo - 1]}"
    return r + (" " + _year(int(y)) if y else "")


def _dmon(m: re.Match, s: str) -> str:
    r = f"{ordinal(int(m.group(1)), _prev_word(s, m.start()))} {m.group(2)}"
    return r + (" " + _year(int(m.group(3))) if m.group(3) else "")


def _hm(m: re.Match, _s: str) -> str:
    h, mi = int(m.group(1)), int(m.group(2))
    return f"{card(h)} Uhr" + (f" {card(mi)}" if mi else "")


def _euro(m: re.Match, _s: str) -> str:
    r = f"{card(_int(m.group(1)))} Euro"
    c = m.group(2)
    if c and int(c):
        r += " " + card(int(c.ljust(2, "0")))
    return r


def _ordm(m: re.Match, s: str) -> str:
    pw, nxt = _prev_word(s, m.start()), m.group(2)
    if nxt[0].islower() or pw.lower() in _ORD_TRIGGER:
        return f"{ordinal(int(m.group(1)), pw)} {nxt}"
    return m.group(0)  # Satzende ("Es gibt 3. Nicht mehr.")


def _dec(m: re.Match, _s: str) -> str:
    return f"{card(int(m.group(1)))} Komma {' '.join(card(int(c)) for c in m.group(2))}"


def normalize(text: str) -> str:
    """Zahlen & Co. ausschreiben (Deutsch). Text ohne Ziffern bleibt bis auf Leerraum gleich."""
    t = " ".join(text.split())
    if not re.search(r"[\d€%&]", t):
        return t
    t = t.replace("€", " Euro").replace("%", " Prozent").replace("&", " und ")
    t = _sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})?(?!\d)", _dmy, t)                      # 3.11.2026
    t = _sub(rf"\b(\d{{1,2}})\.\s*({_MONTH_RE})\b(?:\s+(\d{{4}}))?", _dmon, t)        # 29. Oktober
    t = _sub(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)(?:\s*Uhr)?\b", _hm, t)                 # 9:30 (Uhr)
    t = _sub(r"\b([01]?\d|2[0-4])\s*Uhr\b", lambda m, s: f"{card(int(m.group(1)))} Uhr", t)
    t = _sub(r"\b(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?\s*(?:Euro|EUR)\b", _euro, t)
    t = _sub(r"\b(Jahr|Jahre|anno)\s+(1[89]\d\d|20\d\d)\b",
             lambda m, s: f"{m.group(1)} {_year(int(m.group(2)))}", t)
    t = _sub(r"\b(\d{1,3})\.\s+(\w+)", _ordm, t)                                        # der 2. Versuch
    t = _sub(r"\b(\d+),(\d+)\b", _dec, t)                                               # 3,5
    t = _sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m, s: card(_int(m.group(0))), t)        # 12.000
    t = _sub(r"\b\d+\b", lambda m, s: card(int(m.group(0))), t)
    return " ".join(t.split())
