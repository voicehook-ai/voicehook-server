"""Erster Satz früher an die TTS (Produktentscheidung 22.10., Decision Board "Ja, beides bauen").

Befund (Prod-Log voicehook.timing 22.10., blue/green): der erste Ton kommt 100 bis 220 ms
NACH dem Ende der LLM-Antwort (tts > llm1), obwohl relay._clean_stream schon satzweise
weitergibt. Zwei Puffer halten den fertigen ersten Satz fest:

1. livekit-agents 1.8.3 tts_node: jede TTS-Eingabe läuft durch einen blingfire-
   Satz-Tokenizer im Stream-Modus (tokenize/token_stream.BufferedTokenStream). Der gibt einen
   Satz erst frei, wenn der NÄCHSTE beginnt (`len(tokens) <= 1` -> warten) oder die Eingabe
   endet (end_input). Google-TTS (use_streaming, eigener Tokenizer) und die Selfhost-TTS
   (StreamAdapter) gleich. Bei Deltas typischen ein bis zwei Sätzen heißt das: der erste
   Satz geht erst mit dem Ende der LLM-Antwort an die TTS.
   Mit retain_format=True gibt er ihn frei, sobald Leerraum folgt. `stream.flush()` geht
   NICHT: 1.8.3 verwirft nach dem ersten Segment jeden weiteren Text (tts.py push_text,
   "multiple segments ... deprecated" + return; test_ttsflush belegt es).
   -> sentence_spacer (RelayAgent.tts_node): nach einem fertigen Satz ein Leerzeichen;
   Google-TTS bekommt den Tokenizer mit retain_format=True (voice.build_tts).
2. Text-Transforms: livekits filter_markdown hält das letzte Trennzeichen zurück ("Satz. " ->
   "Satz." + " " wartet), pronounce.tts_transform hielt das letzte Wort bis zum nächsten
   Leerzeichen. -> pronounce gibt ein Wort mit Satzzeichen am Ende sofort frei.
3. outfilter.SpeechFilter beurteilt nur Sätze mit Leerraum NACH dem Satzzeichen; endet ein
   LLM-Chunk genau auf "." wartet der Satz auf den nächsten Chunk.
   -> ends_sentence(): ein Satzende am Pufferende gilt sofort, wenn es eindeutig ist
   (kein Zahlpunkt, keine Abkürzung, Satz lang genug). Das Leerzeichen dahinter setzt
   sentence_spacer als erster TTS-Transform (worker.tts_transforms), nur für die TTS.

Stimmungs-Marken, Filter und Aussprache bleiben unverändert: der Knoten sieht nur Text, der
alle Transforms schon durchlaufen hat. Kein Text im Log. Env VOICEHOOK_TTS_SENTENCE_FLUSH=0
schaltet alles ab (Default an).
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterable, AsyncIterator

ENV = "VOICEHOOK_TTS_SENTENCE_FLUSH"

# Satzende am Pufferende: Satzzeichen, optional schließende Anführung/Klammer, optional Leerraum
_TAIL = re.compile(r"([.!?…]+)[\"'»«)\]]*\s*$")
_LAST_WORD = re.compile(r"(\S+?)[.!?…]+[\"'»«)\]]*\s*$")
# häufige Abkürzungen, nach denen ein Punkt KEIN Satzende ist (Vergleich klein, ohne Punkt)
_ABBR = frozenset({
    "z", "b", "zb", "bzw", "usw", "etc", "ca", "evtl", "ggf", "inkl", "exkl", "bspw", "vgl",
    "nr", "dr", "prof", "hr", "fr", "st", "str", "tel", "min", "std", "sek", "mio", "mrd",
    "d", "h", "dh", "u", "a", "ua", "o", "ä", "oä", "s", "e", "i", "mr", "mrs", "ms", "vs",
    "jan", "feb", "mär", "apr", "jun", "jul", "aug", "sep", "sept", "okt", "nov", "dez",
    "eg", "ie", "approx", "no",
})
MIN_SENTENCE = 12  # kürzere Stücke ("Ja." am Pufferende) warten wie bisher auf mehr Text


def enabled() -> bool:
    return os.environ.get(ENV, "1").strip().lower() not in ("0", "false", "off", "no")


def ends_sentence(text: str, *, min_len: int = MIN_SENTENCE) -> bool:
    """Endet `text` eindeutig mit einem Satz? "!", "?" und "…" immer; "." nur nach einem
    Wort aus Buchstaben, das keine Abkürzung ist (nie nach Ziffern: "1." Liste, "2.5")."""
    if not text or len(text.strip()) < min_len:
        return False
    m = _TAIL.search(text)
    if m is None:
        return False
    marks = m.group(1)
    if any(c in marks for c in "!?…") or len(marks) > 1:
        return True
    w = _LAST_WORD.search(text)
    if w is None:
        return False
    word = w.group(1).strip("\"'»«([").rstrip(".")
    if not word or not word[-1].isalpha():
        return False
    if "." in word:  # "z.B", "d.h", "u.a"
        return False
    return word.lower() not in _ABBR


async def sentence_spacer(text: AsyncIterable[str]) -> AsyncIterator[str]:
    """TTS-Eingabe (nach allen Transforms): endet der bisherige Text mit einem fertigen Satz,
    ohne Leerraum dahinter, folgt sofort ein Leerzeichen. Der Satz-Tokenizer der TTS
    (retain_format=True) gibt den Satz dann frei, statt auf den nächsten Chunk zu warten."""
    seg = ""
    async for chunk in text:
        yield chunk
        seg = (seg + chunk)[-400:]
        if chunk and not chunk[-1].isspace() and ends_sentence(seg):
            yield " "
