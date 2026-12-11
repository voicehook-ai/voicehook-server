"""Satzende rein am Inhalt (Produktentscheidung 22.10., Decision Board #7: "bitte satzende erkennung only").

Vorgabe: keine feste Wartezeit. Satz fertig -> Delta antwortet sofort; Satz unfertig ->
Delta schweigt, bis der Nutzer weiterspricht. Die Obergrenze (max) ist nur Notbremse.

livekit-agents 1.8.3 (voice/audio_recognition._bounce_eou_task) wartet nach dem VAD-Ende
`endpointing.min_delay`; meldet der Satzende-Detektor (inference.TurnDetector, lokal
turn-detector-v1-mini, horcht auf das Audio) "unwahrscheinlich" (p < Schwelle), stattdessen
`max_delay`. Mit min 0 entscheidet also allein der Detektor:
  p >= Schwelle  -> sofort (nur die 0,25 s VAD-Stille bis END_OF_SPEECH)
  p <  Schwelle  -> warten bis max (3 s Notbremse), jedes Weitersprechen bricht das ab.

Zwei Fallen im Bestand, die dieses Modul schließt:
1. Modus "dynamic" lernt min aus den Pausen (EMA, ExpFilter mit Untergrenze min). Mit
   VOICEHOOK_EOT_MIN_S=0 kriecht min so wieder auf Inhabers Pausen (p50 0,75 s, p75 1,65 s):
   doch wieder Sekunden. Semantisch heißt deshalb: kein Lernen, min fest 0.
2. Ohne Vorhersage (Detektor nicht angefragt: Transkript kam ohne VAD-Stille, Sprache nicht
   unterstützt) gäbe min 0 sofortigen Turn mitten im Satz. Dann gilt die technische
   Rückfallzeit VOICEHOOK_EOT_NOPRED_S (Default 0,5 s = bisheriges min). Mit Vorhersage
   wartet livekit ohnehin auf das Ergebnis (höchstens 1 s, DEFAULT_PREDICTION_TIMEOUT).

Die letzte Wahrscheinlichkeit steht als eotp im [timing]-Log (nur Zahl, kein Text), damit
die Schwelle (VOICEHOOK_EOT_DE_THRESHOLD) an echten Turns eingestellt werden kann.

Env: VOICEHOOK_EOT_MODE=semantic (Default) | dynamic | fixed (alter Stand),
VOICEHOOK_EOT_MAX_S (Default 3 im semantischen Modus), VOICEHOOK_EOT_NOPRED_S (0,5).
"""

from __future__ import annotations

import os
import re
from typing import Any

MODES = ("semantic", "dynamic", "fixed")
DEFAULT_MODE = "semantic"
SEMANTIC_MAX_S = 3.0
NOPRED_S = 0.5


def mode() -> str:
    m = os.environ.get("VOICEHOOK_EOT_MODE", DEFAULT_MODE).strip().lower()
    return m if m in MODES else DEFAULT_MODE


def semantic_on() -> bool:
    return mode() == "semantic"


def nopred_s() -> float:
    try:
        return max(0.0, float(os.environ.get("VOICEHOOK_EOT_NOPRED_S", "").strip() or NOPRED_S))
    except ValueError:
        return NOPRED_S


# Kurze vollständige Antworten (P1 23.10.: "Ja," wurde nie abgeschickt). Der Detektor liest
# das Komma bzw. die kurze steigende Silbe als Fortsetzung (p < Schwelle -> max). Besteht der
# ganze bisherige Turn nur aus diesen Wörtern, ist er fertig: Inhaltsregel, keine Zeit und
# keine Wortzahl. "Ja, aber ..." enthält ein anderes Wort und wartet wie bisher.
SHORT_ANSWER_WORDS = frozenset({
    "ja", "nein", "okay", "ok", "okey", "stopp", "stop", "genau", "passt", "mach", "weiter",
    "danke",
    "yes", "no",
})
_SEP = re.compile(r"[\s,.;:!?…]+")


def is_short_answer(text: str | None) -> bool:
    """Nur Wörter aus SHORT_ANSWER_WORDS, Satzzeichen egal ("Ja," "ok." "Ja, genau")."""
    words = [w for w in _SEP.split((text or "").lower()) if w]
    return bool(words) and all(w in SHORT_ANSWER_WORDS for w in words)


class PredictionHint:
    """Was der Detektor zur aktuellen Äußerung weiß: angefragt ja/nein, letzte p, und der
    bisherige Text des Turns (STT-Finals, nur für is_short_answer, nie geloggt)."""

    def __init__(self) -> None:
        self.requested = False
        self.last_p: float | None = None
        self.turn_text = ""

    def on_final(self, text: str) -> None:
        if text:
            self.turn_text = f"{self.turn_text} {text}".strip()

    def reset_turn(self) -> None:
        self.turn_text = ""

    def short_answer(self) -> bool:
        return is_short_answer(self.turn_text)

    def on_predict(self, fut: Any) -> None:
        self.requested = True
        self.last_p = None

        def _done(f: Any) -> None:
            try:
                if not f.cancelled():
                    self.last_p = float(f.result().end_of_turn_probability)
            except Exception:  # noqa: BLE001
                pass

        add = getattr(fut, "add_done_callback", None)
        if callable(add):
            add(_done)

    def on_speech(self) -> None:
        self.requested = False


# Ein Job je Prozess (livekit-Job-Executor): ein Hinweis je Prozess reicht.
HINT = PredictionHint()


def last_probability() -> float | None:
    return HINT.last_p


def wrap_stream(stream: Any, hint: PredictionHint = HINT) -> Any:
    """predict() des Detektor-Streams beobachten (Instanz-Attribut, Klasse bleibt gleich:
    audio_recognition prüft isinstance)."""
    orig = stream.predict

    def predict() -> Any:
        fut = orig()
        hint.on_predict(fut)
        return fut

    stream.predict = predict
    orig_flush = getattr(stream, "flush", None)
    if callable(orig_flush):
        def flush(*a: Any, **kw: Any) -> Any:  # Turn committet oder verworfen: Text neu
            hint.reset_turn()
            return orig_flush(*a, **kw)

        stream.flush = flush
    return stream


def make_endpointing(min_delay: float, max_delay: float, hint: PredictionHint = HINT) -> Any:
    """Endpointing ohne Lernen: min 0, solange der Detektor zu dieser Äußerung angefragt ist,
    sonst die Rückfallzeit; max ist die Notbremse. Ist der Turn eine kurze vollständige
    Antwort (is_short_answer), gilt auch bei "unwahrscheinlich" min: fertig ist fertig."""
    from livekit.agents.voice import endpointing as ep

    class SemanticEndpointing(ep.BaseEndpointing):
        @property
        def min_delay(self) -> float:
            return 0.0 if hint.requested else min(nopred_s(), self._max_delay)

        @property
        def max_delay(self) -> float:
            return self.min_delay if hint.short_answer() else self._max_delay

        def on_start_of_speech(self, started_at: float, overlapping: bool = False) -> None:
            hint.on_speech()
            super().on_start_of_speech(started_at, overlapping)

    return SemanticEndpointing(min_delay=min_delay, max_delay=max_delay)
