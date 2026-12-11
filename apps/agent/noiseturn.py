"""Geräusch-Turns brechen keine Sprachausgabe ab (Produktentscheidung 28.10.2026, Live-Test spark-drift-quartz:
Tischklopfen unterbrach die laufende Ansage).

Ablauf im Call: das Klopfen öffnet kurz die VAD (0,5 s), Deepgram macht daraus ein Wort mit drei
Zeichen, livekit beendet den Nutzer-Turn und bricht in `_user_turn_completed_task` die laufende
Ausgabe ab ("user_turn"); die 1,0-s-Schwelle für Barge-in (relay.barge_min_s) greift dort nicht.
Die Relay erkennt danach zwar "keine Nutzersprache" und spielt den Rest neu, hörbar ist aber der
Schnitt.

Regel (Code, kein Modell): spricht gerade Delta oder ein Agent und der neue Turn war kürzer als
relay.barge_min_s() UND enthält nur Füllwörter oder genau ein Wort mit höchstens NOISE_MAX_CHARS
Buchstaben UND kein Stoppwort (userstop.is_barge_stop), dann ist er ein Geräusch: livekit
verwirft ihn wie bei min_words (kein Abbruch, keine Antwort). Stoppwörter und jede echte
Äußerung brechen wie bisher ab. Log nur Metadaten (Wortzahl, Dauer), nie der Text.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("voicehook.noiseturn")

NOISE_MAX_CHARS = 3   # "Ja.", "Oh", "Hm": so kurz kommen Klopfer/Knacken aus der Spracherkennung


def is_noise_turn(text: str | None, speech_s: float | None, min_s: float) -> bool:
    """Geräusch statt Sprache? Dauer unbekannt zählt als lang (lieber abbrechen als schlucken)."""
    from .userstop import _words, is_barge_stop, is_filler

    t = text or ""
    if is_barge_stop(t) or "?" in t:   # Stoppwort oder Frage ("Was?"): Mensch will etwas
        return False
    if speech_s is None or speech_s >= min_s:
        return False
    w = _words(t)
    if is_filler(t):
        return True
    return len(w) == 1 and len(w[0]) <= NOISE_MAX_CHARS


def _speech_s(info: Any) -> float | None:
    m = getattr(info, "metrics", None)
    a, b = getattr(m, "started_speaking_at", None), getattr(m, "stopped_speaking_at", None)
    if a is None or b is None:
        return None
    return max(0.0, float(b) - float(a))


def install() -> None:
    """AgentActivity.on_end_of_turn umhüllen (livekit-agents 1.8.3, idempotent)."""
    from livekit.agents.voice import agent_activity

    cls = agent_activity.AgentActivity
    if getattr(cls.on_end_of_turn, "_vh_noise", False):
        return
    orig = cls.on_end_of_turn

    def on_end_of_turn(self, info):  # noqa: ANN001, ANN202
        cur = getattr(self, "_current_speech", None)
        if cur is not None and getattr(cur, "allow_interruptions", False) and not getattr(cur, "interrupted", False):
            from .relay import barge_min_s

            dur = _speech_s(info)
            if is_noise_turn(getattr(info, "new_transcript", ""), dur, barge_min_s()):
                from .userstop import _words

                log.info("[barge-noise] Geräusch-Turn verworfen, Ausgabe läuft weiter (woerter=%d dauer=%.2fs)",
                         len(_words(getattr(info, "new_transcript", "") or "")), dur or 0.0)
                cancel = getattr(self, "_cancel_preemptive_generation", None)
                if callable(cancel):
                    cancel()
                return False
        return orig(self, info)

    on_end_of_turn._vh_noise = True  # type: ignore[attr-defined]
    cls.on_end_of_turn = on_end_of_turn
