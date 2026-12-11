"""Satz-Audio-Cache und TTS-Zeichenzähler der Operator-Stimmen (Kosten-Hebel 3, 22.10.2026).

Befund Kostenanalyse Call orbit-prime-brisk-57DM: von 83.696 Zeichen Router-Ansagen wurden
rund 22.000 synthetisiert, aber nie gehört (Vorab-Synthese der ganzen nächsten Aussage, die
dann ersetzt/verworfen wurde, Rest nach Barge-in). Synthese läuft deshalb jetzt satzweise
und erst kurz vor dem Hören (opvoice.SpeechAudio); dieser Modul hält

- AudioCache: fertige Frames je (Stimme, Sprache, Tempo, Satz), nur im Speicher und nur für
  den laufenden Call (eine Instanz je OperatorVoices = je Worker-Job), begrenzt nach Einträgen
  und Bytes (LRU). Nie auf Platte: Sätze sind Gesprächsinhalt. Wiederkehrende Sätze im Call
  (Beitrittsgruß, feste Ansagen, der Rest einer abgebrochenen Aussage ab Satzanfang, gleiche
  Meldung nochmal) kosten so nur einmal TTS-Zeichen.
- TtsMeter: Zähler je Call, nur Zahlen (nie Text): requested = was der alte Pfad (ganze
  Aussage auf einmal) synthetisiert hätte, synth = wirklich an die TTS geschickt, cached =
  aus dem Cache, heard = an die Wiedergabe übergeben (Frames von livekit abgeholt).
"""

from __future__ import annotations

import os
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

CACHE_MAX_ENTRIES = 256
CACHE_MAX_BYTES = 32 * 1024 * 1024  # 24 kHz mono 16 bit: ~11 min Audio


def lazy_enabled() -> bool:
    """Satzweise, späte Synthese (Default an). VOICEHOOK_TTS_LAZY=0: alter Pfad (ganze Aussage
    auf einmal, Vorab-Synthese der nächsten sofort), Rückfall ohne Code-Änderung."""
    return os.environ.get("VOICEHOOK_TTS_LAZY", "1").strip() not in ("0", "false", "no", "off")


def cache_enabled() -> bool:
    return os.environ.get("VOICEHOOK_TTS_CACHE", "1").strip() not in ("0", "false", "no", "off")


def tts_key(tts: Any) -> tuple:
    """Stimme, Sprache, Tempo, Abtastrate einer TTS-Instanz (livekit-plugins-google _opts).
    Unbekannte Form (Testattrappe): Instanz-Identität, nie zwei Stimmen unter einem Schlüssel."""
    opts = getattr(tts, "_opts", None)
    voice = getattr(opts, "voice", None)
    name = getattr(voice, "name", None)
    if name:
        return (name, getattr(voice, "language_code", None), getattr(opts, "speaking_rate", None),
                getattr(opts, "sample_rate", None))
    return ("tts", getattr(tts, "voice", None), id(tts))


def _nbytes(frame: Any) -> int:
    data = getattr(frame, "data", None)
    if data is None:
        return 64
    try:
        return memoryview(data).nbytes
    except TypeError:
        return 64


class AudioCache:
    """LRU der fertig synthetisierten Satz-Frames (nur Speicher, nur dieser Call)."""

    def __init__(self, max_entries: int = CACHE_MAX_ENTRIES, max_bytes: int = CACHE_MAX_BYTES) -> None:
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._d: OrderedDict[tuple, tuple[list, int]] = OrderedDict()
        self.bytes = 0

    def __len__(self) -> int:
        return len(self._d)

    def get(self, key: tuple) -> list | None:
        hit = self._d.get(key)
        if hit is None:
            return None
        self._d.move_to_end(key)
        return hit[0]

    def put(self, key: tuple, frames: list) -> None:
        if not frames:
            return
        size = sum(_nbytes(f) for f in frames)
        if size > self.max_bytes:
            return
        old = self._d.pop(key, None)
        if old is not None:
            self.bytes -= old[1]
        self._d[key] = (list(frames), size)
        self.bytes += size
        while self._d and (len(self._d) > self.max_entries or self.bytes > self.max_bytes):
            _k, (_f, s) = self._d.popitem(last=False)
            self.bytes -= s

    def clear(self) -> None:
        self._d.clear()
        self.bytes = 0


@dataclass
class TtsMeter:
    """TTS-Zeichen der Operator-Stimmen je Call (nur Zahlen)."""

    requested: int = 0
    synth: int = 0
    cached: int = 0
    heard: int = 0

    def summary(self) -> dict[str, int]:
        return {"tts_chars_requested": self.requested, "tts_chars_synth": self.synth,
                "tts_chars_cached": self.cached, "tts_chars_heard": self.heard,
                "tts_chars_saved": max(0, self.requested - self.synth)}

    def log_line(self) -> str:
        s = self.summary()
        return (f"[tts-chars] requested={s['tts_chars_requested']} synth={s['tts_chars_synth']} "
                f"cached={s['tts_chars_cached']} heard={s['tts_chars_heard']} "
                f"saved={s['tts_chars_saved']}")
