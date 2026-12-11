"""Aussprache-Korrekturen für die TTS (Produktentscheidung 18.10.2026: "gemergt" klang wie "gemerkt").

Google Chirp3-HD liest englische Lehnwörter in deutschen Sätzen deutsch. Hier steht EINE
Ersetzungstabelle (Lautschrift auf Deutsch), die nur auf den Text wirkt, der zur TTS geht:
als Callable in AgentSession(tts_text_transforms=...) (worker.build_session). Damit gilt
sie für Deltas eigene Ausgabe (tts_node) UND für operator.say in Operator-Stimme
(opvoice.tts_frames liest dieselben session.options.tts_text_transforms). Transkript,
Chat-Anzeige und History bleiben unverändert: die laufen über transcription_node, nicht
über die TTS-Transforms.

Nur bei Call-Sprache Deutsch (lang.current() == "de"); Englisch bleibt unangetastet.

Warum keine Google custom_pronunciations (IPA, laut Doku für Chirp3-HD verfügbar):
Preview-Status, gilt pro TTS-Instanz (Sprachwechsel im Call und Operator-Stimmen müssten
mitgeführt werden) und die IPA-Wirkung ist nur per bezahltem Live-Call prüfbar. Die
Lautschrift-Tabelle ist deterministisch und offline testbar.

Erweitern: Eintrag in _DE ergänzen (Schlüssel klein, Wortform exakt; Groß/Klein des
Originals wird übernommen). Kandidaten für später: deploy, PR.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator

from . import lang as call_lang
from . import ttsflush

# Wortform (klein) -> deutsche Lautschrift für die TTS
_DE: dict[str, str] = {
    "gemergt": "gemörtscht",
    "gemerged": "gemörtscht",
    "mergen": "mörtschen",
    "mergt": "mörtscht",
    "merge": "mörtsch",
}

# Längste Form zuerst, damit "mergen" nicht als "merge"+"n" greift (zusätzlich \b).
_DE_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _DE), key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def _keep_case(src: str, dst: str) -> str:
    if len(src) > 1 and src.isupper():
        return dst.upper()
    if src[:1].isupper():
        return dst[:1].upper() + dst[1:]
    return dst


def respell(text: str, lang: str | None = None) -> str:
    """Text für die TTS umschreiben (nur Deutsch); andere Sprachen unverändert."""
    if (lang or call_lang.current()) != call_lang.DE or not text:
        return text
    return _DE_RE.sub(lambda m: _keep_case(m.group(0), _DE[m.group(0).lower()]), text)


_WORD_END = (".", "!", "?", "…", ",", ";", ":")


async def tts_transform(text: AsyncIterable[str]) -> AsyncIterator[str]:
    """livekit-TextTransform: Chunks puffern bis zur letzten Wortgrenze, damit ein
    gestreamtes "ge"+"mergt" als ganzes Wort ersetzt wird; Rest am Stream-Ende."""
    buf = ""
    async for chunk in text:
        buf += chunk
        cut = max(buf.rfind(" "), buf.rfind("\n"))
        if buf.endswith(_WORD_END) and ttsflush.enabled():
            cut = len(buf) - 1   # Wort mit Satzzeichen ist fertig: nicht bis zum nächsten Chunk halten
        if cut >= 0:
            yield respell(buf[: cut + 1])
            buf = buf[cut + 1 :]
    if buf:
        yield respell(buf)
