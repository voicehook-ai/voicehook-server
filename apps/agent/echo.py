"""Echo eigener Ausgabe verwerfen (P1 23.10.2026, Raum lucid-vivid-nova-Z3WT).

Router-Ansagen und Deltas Antworten kamen als Nutzer-Turns "Inhaber hat gesagt" zurück: die
eigene Sprachausgabe lief hörbar ins Mikrofon (im Beleg ca. 22 s verzögert, also nicht von
der Browser-Echounterdrückung zu entfernen) und Deepgram schrieb sie als Sprecher S2 mit. Der
Hauptsprecher-Filter verwarf die ersten Stücke, schaltete nach 11,5 s Echo aber auf S2 um;
danach ging das Echo durch und Inhabers eigene Sätze wurden verworfen.

Regel (Inhalt, keine Zeitgrenze, Inhaber-Dauerregel): ein finales Nutzer-Transkript, das
inhaltlich einem Text entspricht, den Delta oder ein Agent gerade spricht oder seit dem
vorletzten echten Nutzer-Turn gesprochen hat, wird verworfen, bevor es Hauptsprecher-Filter,
Delta oder Agenten erreicht. Vorletzter statt letzter Turn: kommt das Echo verzögert, hat der
Nutzer oft schon geantwortet, bevor es eintrifft.

Abgleich: Wortfolgen-Überdeckung. Jedes Wort des Transkripts, das Teil eines Wortpaares
(Bigramm) des gesprochenen Textes ist, gilt als überdeckt; ab ECHO_COVER Anteil ist es Echo.
Transkripte unter MIN_WORDS Wörtern werden nie verworfen ("Ja", "Nein, danke", auch wenn die
Wörter in der Ansage vorkamen; kein Konflikt mit dem Hauptsprecher-Filter #658).

Gesprochener Text: was transcription_node je Ausgabe ausgibt (laufend, ab Sprechbeginn) und
beim Ende das tatsächlich Gesprochene aus conversation_item_added (bei Abbruch nur der
gehörte Teil, wie spoken_chars). Nur im Speicher, nie im Log; im Log nur die Länge.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

logger = logging.getLogger("voicehook.echo")

MIN_WORDS = 3          # kürzere Transkripte gehen immer durch (kurze Antworten)
ECHO_COVER = 0.7       # Anteil überdeckter Wörter, ab dem ein Transkript Echo ist
_MAX_ENTRIES = 64      # Speicherschutz, keine Zeitgrenze

_WORD = re.compile(r"[a-zäöüß0-9]+")


def words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("ß", "ss"))


def _bigrams(ws: list[str]) -> set[tuple[str, str]]:
    return {(ws[i], ws[i + 1]) for i in range(len(ws) - 1)}


def coverage(heard: str, spoken: list[str]) -> float:
    """Anteil der Wörter von `heard`, die in einem Wortpaar eines gesprochenen Textes stehen."""
    w = words(heard)
    if not w:
        return 0.0
    pairs: set[tuple[str, str]] = set()
    for s in spoken:
        pairs |= _bigrams(words(s))
    if not pairs:
        return 0.0
    hit = [False] * len(w)
    for i in range(len(w) - 1):
        if (w[i], w[i + 1]) in pairs:
            hit[i] = hit[i + 1] = True
    return sum(hit) / len(w)


def is_echo_of(heard: str, spoken: list[str]) -> bool:
    """Gibt `heard` einen der gesprochenen Texte wieder? Kurze Antworten nie."""
    if len(words(heard)) < MIN_WORDS:
        return False
    return coverage(heard, spoken) >= ECHO_COVER


class EchoGuard:
    """Merkt sich, was die Ausgabe gerade spricht bzw. gesprochen hat, und verwirft Echos."""

    def __init__(self) -> None:
        self._gen = 0                              # Zähler echter Nutzer-Turns
        self._said: dict[str, list] = {}           # Ausgabe-id -> [Text, Generation]
        self.dropped = 0

    # ── Ausgabe ────────────────────────────────────────────────────────────
    def chunk(self, key: str, text: str) -> None:
        """Stück einer laufenden Ausgabe (transcription_node, ab Sprechbeginn)."""
        if not key or not text:
            return
        e = self._said.get(key)
        if e is None:
            self._said[key] = [str(text), self._gen]
            self._trim()
        else:
            e[0] += str(text)
            e[1] = self._gen

    def spoken(self, key: str, text: str) -> None:
        """Tatsächlich Gesprochenes einer Ausgabe (conversation_item_added); ersetzt die Stücke."""
        if not text:
            return
        self._said[key or f"_{len(self._said)}_{self._gen}"] = [str(text), self._gen]
        self._trim()

    def _trim(self) -> None:
        while len(self._said) > _MAX_ENTRIES:
            self._said.pop(next(iter(self._said)))

    # ── Nutzer ─────────────────────────────────────────────────────────────
    def user_turn(self, text: str | None) -> None:
        """Echter Nutzer-Turn (kein Echo, keine kurze Antwort): ältere Ausgaben altern."""
        if len(words(text or "")) < MIN_WORDS:
            return
        if self.is_echo(text or ""):
            return
        self._gen += 1
        for k in [k for k, e in self._said.items() if e[1] < self._gen - 1]:
            del self._said[k]

    def texts(self) -> list[str]:
        return [e[0] for e in self._said.values()]

    def is_echo(self, heard: str) -> bool:
        return is_echo_of(heard, self.texts())

    def accept(self, heard: str) -> bool:
        """False = Echo, verwerfen (Log nur die Länge)."""
        if not self.is_echo(heard):
            return True
        self.dropped += 1
        logger.info("[echo] verworfen len=%d", len(heard or ""))
        return False

    async def filter(self, events: AsyncIterable[Any]) -> AsyncIterator[Any]:
        """Filtert den STT-Ereignisstrom: Echo-FINALs werden leer (wie speaker.py)."""
        from livekit.agents import stt

        async for ev in events:
            if (
                getattr(ev, "type", None) == stt.SpeechEventType.FINAL_TRANSCRIPT
                and ev.alternatives
                and ev.alternatives[0].text
                and not self.accept(ev.alternatives[0].text)
            ):
                orig = ev.alternatives[0]
                blank = stt.SpeechData(
                    language=orig.language, text="",
                    start_time=orig.start_time, end_time=orig.end_time,
                    speaker_id=getattr(orig, "speaker_id", None),
                )
                # Leeres INTERIM löscht das Zwischenergebnis, leeres FINAL schließt ohne Text.
                yield stt.SpeechEvent(type=stt.SpeechEventType.INTERIM_TRANSCRIPT,
                                      request_id=ev.request_id, alternatives=[blank])
                yield stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                                      request_id=ev.request_id, alternatives=[blank])
                continue
            yield ev
