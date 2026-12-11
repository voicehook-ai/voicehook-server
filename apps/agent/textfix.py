"""Doppelt kodiertes UTF-8 in Agenten-Text reparieren (Produktentscheidung 17.10.).

Ein Agent schickte per Bridge "prÃ¼fen" statt "prüfen": UTF-8-Bytes, die als Latin-1
bzw. cp1252 gelesen und erneut als UTF-8 kodiert wurden (z. B. perl mit -CS auf
Byte-Strings). Repariert werden nur die typischen Muster, und nur wenn die Bytes streng
als UTF-8 dekodieren und das Ergebnis im erwarteten Bereich liegt:

  Ã/Â + 1 Zeichen       -> U+0080..U+00FF  (ä ö ü ß é ° © …)      "prÃ¼fen" -> "prüfen"
  Å/Æ/Ë + 1 Zeichen     -> nur Œ œ Š š Ÿ Ž ž ƒ ˆ ˜ (Zwischenstufe bei zweifacher Kodierung)
  â + 2 Zeichen         -> U+2000..U+2FFF  (– — „ “ … € → ✅ ⚠)    "â€“" -> "–"
  ï + 2 Zeichen         -> U+FE00..U+FE0F  (Variation Selector hinter Emojis)
  ð + 3 Zeichen         -> U+1F000..U+1FAFF (Emojis)               "ðŸ˜€" -> "😀"

Andere Lead-Bytes (Ä, ß, ä …) bleiben bewusst draußen: "Gruß“" wäre sonst ß+“ = gültiges
UTF-8 (U+07D3) und echter Text ginge kaputt. U+0080..U+009F (C1) kommt in echtem Text nie
vor, nur als Zwischenstufe, wenn Latin-1 zweimal gelesen wurde. Korrekter Text, auch Emojis, bleibt
unverändert; "ae/ue" wird nie umgeschrieben.
"""

from __future__ import annotations

import re
from typing import Any

# Zeichen -> Byte, wie ein cp1252-Decoder es erzeugt hätte; die in cp1252 undefinierten
# Bytes (0x81, 0x8D, 0x8F, 0x90, 0x9D) und die Latin-1-Lesart aller C1-Bytes zusätzlich.
_BYTE: dict[str, int] = {}
for _b in range(0x80, 0x100):
    try:
        _BYTE[bytes([_b]).decode("cp1252")] = _b
    except UnicodeDecodeError:
        _BYTE[chr(_b)] = _b
for _b in range(0x80, 0xA0):
    _BYTE.setdefault(chr(_b), _b)

_CONT = "[" + "".join(re.escape(c) for c, b in _BYTE.items() if 0x80 <= b <= 0xBF) + "]"
_SEQ = re.compile(f"[ÂÃÅÆË]{_CONT}|[âï]{_CONT}{{2}}|ð{_CONT}{{3}}")
_LEAD = re.compile("[ÂÃÅÆËâïð]")
# cp1252-Zeichen für 0x80..0x9F oberhalb von Latin-1 (Œ œ Š š Ÿ Ž ž ƒ ˆ ˜ und – — „ …)
_CP1252_HI = frozenset(c for c, b in _BYTE.items() if b <= 0x9F and ord(c) > 0xFF)


def _plausible(ch: str, n: int) -> bool:
    cp = ord(ch)
    if n == 2:
        return 0x80 <= cp <= 0xFF or ch in _CP1252_HI
    if n == 3:
        return 0x2000 <= cp <= 0x2FFF or 0xFE00 <= cp <= 0xFE0F
    return 0x1F000 <= cp <= 0x1FAFF


def _one(m: re.Match[str]) -> str:
    seq = m.group(0)
    try:
        ch = bytes(_BYTE[c] for c in seq).decode("utf-8")
    except UnicodeDecodeError:
        return seq
    return ch if len(ch) == 1 and _plausible(ch, len(seq)) else seq


def fix_text(s: str) -> str:
    """Doppelt kodierte Folgen zurück in die gemeinten Zeichen; sonst unverändert.
    Bis zu drei Runden (mehrfach kodiert, wenn mehrere Schichten falsch umkodieren)."""
    if not isinstance(s, str) or not _LEAD.search(s):
        return s
    for _ in range(3):
        out = _SEQ.sub(_one, s)
        if out == s:
            break
        s = out
    return s


def fix_deep(v: Any) -> Any:
    """fix_text auf jeden String in dict/list (Werte, keine Schlüssel)."""
    if isinstance(v, str):
        return fix_text(v)
    if isinstance(v, dict):
        return {k: fix_deep(x) for k, x in v.items()}
    if isinstance(v, list):
        return [fix_deep(x) for x in v]
    return v


# ----- Kürzen nur an Wortgrenzen (Produktentscheidung 23.10.2026) ------------------------------------------
# Live: Inhabers Text stand im Aktivitätsfeed und im Kontext mitten im Wort abgeschnitten ([:120],
# [:160]). Wo eine Anzeige wirklich eine Länge braucht (eine Feed-Zeile auf der Seite, die
# CLI-Parität der Notiz), wird an der letzten Wortgrenze davor gekürzt, mit Auslassungszeichen.
# Kontext für Agenten wird nicht gekürzt (fit_listing regelt dort nur die Paketgröße).
ELLIPSIS = "…"


def cut_words(text: object, limit: int) -> str:
    """`text` höchstens `limit` Zeichen, nie mitten im Wort: bis zum letzten Leerzeichen davor,
    ohne hängendes Satzzeichen, dann "…". Ein einziges überlanges Wort (URL) wird hart gekürzt."""
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    head = s[: max(1, limit - len(ELLIPSIS)) + 1]
    cut = head.rfind(" ")
    head = head[:cut] if cut > 0 else head[:-1]
    return head.rstrip(" ,;:-–") + ELLIPSIS
