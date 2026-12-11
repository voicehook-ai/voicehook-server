"""Barge-in nur bei echter Sprache (Produktentscheidung 29.10.2026: Händeklatschen unterbrach Delta).

Ursache: Barge-in kommt aus der Silero-VAD allein (Delta-Strom: deltastream.install, alter
Pfad: livekit on_vad_inference_done), Schwelle interruption.min_duration (relay.barge_min_s).
Eine Klatsch-/Klopfserie hält Silero teils für über 1 s zusammenhängende Sprache
(tests/fixtures/audio/claps.wav: 1,15 s), die Ausgabe bricht ab, obwohl niemand spricht.

Regel (Code, kein Modell): eine laufende Ausgabe bricht über Audio-Aktivität
(AgentActivity._interrupt_by_audio_activity, beide Pfade) erst ab, wenn seit Beginn dieser
Sprachphase (VAD-Sprechbeginn) die Spracherkennung mindestens ein echtes Wort geliefert hat:
Interim oder Final, kein Füllwort (userstop.is_filler), leere Transkripte zählen nicht; ein
Stoppwort (userstop.is_barge_stop) zählt immer. Die VAD-Mindestdauer bleibt zweite Bedingung
(prüfen die Aufrufer wie bisher). Wollte die VAD schon abbrechen und kommt das Wort danach,
bricht das Transkript ab (im manual-Modus ruft livekit bei Transkripten nicht nach).
Stoppwörter schneiden zusätzlich sofort über die Relay (relay._cut_now), unabhängig von hier.

livekits interruption.min_words passt nicht: zählt Füllwörter und Geräusch-Wörter ("Ja.",
"Hm") als Wort und verwirft im alten Pfad zusätzlich ganze Nutzer-Turns (on_end_of_turn).
Log nur Metadaten, nie Text.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("voicehook.bargeword")

# Power-Modus mit eigener Spracherkennung (Gateway/Parakeet, power_stt.GatewaySTT): sie liefert erst
# am Segmentende Text, nie Interims; mit Wort-Pflicht ließe sich Delta erst unterbrechen, wenn die
# Person fertig ist (Produktentscheidung 05.11.: "der lässt sich nicht unterbrechen"). Dann reicht die VAD
# (Mindestdauer prüfen die Aufrufer wie bisher). Ein Job-Prozess = ein Call: Schalter je Prozess.
_VAD_ONLY = {"on": False}


def set_vad_only(on: bool) -> None:
    if _VAD_ONLY["on"] != bool(on):
        log.info("[barge-word] vad_only=%s", bool(on))
    _VAD_ONLY["on"] = bool(on)


def is_real_speech(text: str | None) -> bool:
    """Ein echtes Wort im Transkript? Stoppwort ja, nur Füllwörter/leer nein."""
    from .userstop import is_barge_stop, is_filler

    t = (text or "").strip()
    if not t:
        return False
    return is_barge_stop(t) or not is_filler(t)


def _interruptible(act: Any) -> bool:
    cur = getattr(act, "_current_speech", None)
    return (cur is not None and getattr(cur, "allow_interruptions", False)
            and not getattr(cur, "interrupted", False))


def install(cls: Any = None) -> None:
    """AgentActivity umhüllen (livekit-agents 1.8.3, idempotent): Sprechbeginn setzt die Phase
    zurück, Transkripte bestätigen sie, _interrupt_by_audio_activity wartet auf die Bestätigung.
    `cls` nur für Tests (Attrappe mit denselben Methoden)."""
    if cls is None:
        from livekit.agents.voice import agent_activity

        cls = agent_activity.AgentActivity
    if getattr(cls._interrupt_by_audio_activity, "_vh_word", False):
        return
    orig_interrupt = cls._interrupt_by_audio_activity
    orig_start = cls.on_start_of_speech
    orig_interim = cls.on_interim_transcript
    orig_final = cls.on_final_transcript

    def _interrupt_by_audio_activity(self):  # noqa: ANN001, ANN202
        if _interruptible(self) and not _VAD_ONLY["on"] and not getattr(self, "_vh_word_ok", False):
            if not getattr(self, "_vh_word_wait", False):
                self._vh_word_wait = True
                log.info("[barge-word] VAD-Sprache ohne Wort, Ausgabe läuft weiter")
            return None
        return orig_interrupt(self)

    def on_start_of_speech(self, ev, speech_start_time):  # noqa: ANN001, ANN202
        self._vh_word_ok = self._vh_word_wait = False
        return orig_start(self, ev, speech_start_time)

    def _heard(self, ev) -> None:  # noqa: ANN001
        try:
            text = ev.alternatives[0].text
        except (AttributeError, IndexError):
            return
        if getattr(self, "_vh_word_ok", False) or not is_real_speech(text):
            return
        self._vh_word_ok = True
        if getattr(self, "_vh_word_wait", False):   # VAD wollte schon: jetzt abbrechen
            self._vh_word_wait = False
            if _interruptible(self):
                log.info("[barge-word] Wort bestätigt, Ausgabe abgebrochen")
                orig_interrupt(self)

    def on_interim_transcript(self, ev, *, speaking=None):  # noqa: ANN001, ANN202
        _heard(self, ev)
        return orig_interim(self, ev, speaking=speaking)

    def on_final_transcript(self, ev, *, speaking=None):  # noqa: ANN001, ANN202
        _heard(self, ev)   # vor livekit: dessen Abbruch-Aufruf (alter Pfad) sieht das Wort schon
        return orig_final(self, ev, speaking=speaking)

    _interrupt_by_audio_activity._vh_word = True  # type: ignore[attr-defined]
    cls._interrupt_by_audio_activity = _interrupt_by_audio_activity
    cls.on_start_of_speech = on_start_of_speech
    cls.on_interim_transcript = on_interim_transcript
    cls.on_final_transcript = on_final_transcript
