"""Ordnungszahlen als Wort vor JEDER Sprachausgabe (Produktentscheidung 10.11.2026 im Call, wörtlich: „Du musst die
Wörter über Zahlen wörtlich generieren. Wenn Du 4 Punkts schreibst, dann liest der 4. Anstatt viertens.
Musst viertens schreiben. Das muss im Systemprompt von Delta fest integriert sein und nicht mehr
rausgenommen werden.“).

Zwei Ebenen: die Regel ORDINAL_RULE steht fest in jedem Kern (core.py, v5graph.py), und dieser Code
wandelt vor der TTS um, was trotzdem als Ziffer kommt, auch in Agenten-Texten, die Delta vorliest
(operator.say, Karten, Ansagen). Nur Deutsch; englische Calls bleiben unverändert.

  "4. Kosten prüfen" (Aufzählung am Satz- bzw. Zeilenanfang) -> "Viertens, Kosten prüfen"
  "am 4. November", "am 4.11." -> "am vierten November"
  "der 4. Punkt" -> "der vierte Punkt", "zum 2. Mal" -> "zum zweiten Mal"
  "Es gibt 3." (Satzende) bleibt.
Guard: tests/test_ordinal_speech.py prüft Regel UND Transform; fehlt eins, schlägt der Test fehl.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator

from num2words import num2words

from . import lang as call_lang
from . import normalize_de as nd
from . import ttsflush

# Aufzählungsmarke: Text- oder Zeilenanfang bzw. nach Satzzeichen/Doppelpunkt, dann "N. " + Wort
_LIST = re.compile(r"(^|\n|[.!?:;]\s+)(\d{1,2})\.\s+(?=[^\W\d_])")


def adverb(n: int) -> str:
    """4 -> "viertens", 1 -> "erstens", 20 -> "zwanzigstens"."""
    base = num2words(n, lang="de", to="ordinal")   # "vierte"
    return base[:-1] + "ens" if base.endswith("e") else base + "ens"


def _list_marker(m: re.Match) -> str:
    word = adverb(int(m.group(2)))
    return f"{m.group(1)}{word[:1].upper() + word[1:]}, "


def speak_ordinals(text: str) -> str:
    """Ordnungszahlen in `text` als Wort (Deutsch). Text ohne "N." bleibt gleich."""
    if not text or not re.search(r"\d\.", text):
        return text
    t = nd._sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})?(?!\d)", nd._dmy, text)               # 4.11.(2026)
    t = nd._sub(rf"\b(\d{{1,2}})\.\s*({nd._MONTH_RE})\b(?:\s+(\d{{4}}))?", nd._dmon, t)  # 4. November
    t = _LIST.sub(_list_marker, t)                                                       # 4. Kosten
    t = nd._sub(r"\b(\d{1,3})\.\s+(\w+)", nd._ordm, t)                                   # der 4. Punkt
    return t


def active() -> bool:
    return not call_lang.is_en()


# Satzgrenze: Leerraum nach Satzzeichen hinter einem Buchstaben (nie "4." oder "2.5"), oder Zeilenumbruch
_BOUNDARY = re.compile(r"(?<=[^\W\d_][.!?…])\s+|(?<=[!?…])\s+|\n")


async def tts_transform(text: AsyncIterable[str]) -> AsyncIterator[str]:
    """livekit-TextTransform: gibt ganze Sätze frei (bis zur letzten Satzgrenze), damit Kasus und
    Aufzählung ihren Kontext haben ("der" + "4. Punkt" kommen nie getrennt an). Die TTS spricht ohnehin
    satzweise; ttsflush.sentence_spacer setzt das Leerzeichen nach einem fertigen Satz sofort.
    Englisch: unverändert durch."""
    buf = ""
    async for chunk in text:
        if not active():
            if buf:
                yield buf
                buf = ""
            yield chunk
            continue
        buf += chunk
        if ttsflush.enabled() and ttsflush.ends_sentence(buf):
            # fertiger Satz am Pufferende (nie nach "4."): sofort frei, nicht auf das Leerzeichen
            # warten, das filter_markdown bis zum nächsten Chunk hält (test_ttsflush Positivkontrolle)
            out, buf = buf, ""
            yield speak_ordinals(out)
            continue
        last = None
        for last in _BOUNDARY.finditer(buf):  # noqa: B007  letzte Grenze
            pass
        if last is not None:
            out, buf = buf[: last.end()], buf[last.end():]
            yield speak_ordinals(out)
    if buf:
        yield speak_ordinals(buf) if active() else buf
