"""v5-Verhalten je Job (Produktentscheidung 05.11.: "wie v5 plus die Fähigkeiten von v4, aber nicht alles
vorliest, sondern wie v5 + stumme Anzeigen"; "der Auto-Turn ist Quatsch, das hatte v5 nicht mehr").

Ein Worker-Job ist ein Prozess (wie lang.set_current): der Entrypoint setzt set_active(True), wenn
der Call im v5-Modus läuft (worker: live_uses_pipeline / normal_uses_v5), sonst False. Ist v5 an,
spricht Delta nie von selbst: kein Status-Takt, keine Solo-Ansagen, kein Turn nach Board-,
Aktivitäts-, Entscheidungs- oder Agenten-Ereignissen, keine Begrüßung oder Erinnerung. Delta spricht
nur als Antwort auf den Menschen; operator say (Agenten lassen sprechen) bleibt hörbar. Die
Anzeigen im Browser (Datenkanäle) laufen unverändert weiter.

Satzende (Messung Prod 05.11., Raum prime-onyx-lucid-H4S9: eot=3259 ms in jedem Turn): Delta-Strom
wartet min_silence_s (1,0 s) nach dem VAD-Ende, dann commit_user_turn mit livekits Standard
transcript_timeout=2,0 s. Das Final kam schon vorher (Finalize beim VAD-Ende), liegt beim Commit
aber mehr als 0,5 s zurück, also wartet livekit die vollen 2 s auf ein weiteres Final, das nie
kommt (Sprachfilter zu). 1,0 + 2,0 + Laufzeit = 3,26 s. v5 wartet wie der Prototyp kurz nach der
Stille (local.html END_MS=600 ms ab letzter Rede; Silero meldet das VAD-Ende selbst schon ~0,55 s
nach der letzten Rede) und wartet beim Commit höchstens 0,6 s auf ein spätes Final.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("voicehook.v5mode")

_state = {"on": False}

# Restwartezeit nach dem VAD-Ende, bevor Delta entscheidet (v4: deltastream 1,0 s)
DEFAULT_MIN_SILENCE_S = 0.3
# Nachwarten in commit_user_turn auf ein weiteres Final (livekit-Standard 2,0 s). Nur eine Obergrenze:
# livekit wartet gar nicht, wenn das letzte Final höchstens 0,5 s alt ist, und macht sofort weiter,
# sobald ein Final kommt. 0,6 s (Review PR 818): ein spätes Final darf keinen Satz abschneiden.
DEFAULT_COMMIT_TIMEOUT_S = 0.6
# Steht beim Commit kein Interim offen, ist das letzte Final schon da und das Gesagte vollständig: nur kurz
# nachwarten (D1, Abnahme 09.12.: jeder Commit wartete die vollen 0,6 s, weil das letzte Final wegen 1,2 s Stille
# älter als 0,5 s war). Rückweg: VOICEHOOK_V5_COMMIT_FAST_S=0.6.
DEFAULT_COMMIT_FAST_S = 0.05


def set_active(on: bool) -> None:
    _state["on"] = bool(on)


def active() -> bool:
    return _state["on"]


def blocks(what: str) -> bool:
    """True = v5 an, diese eigene Ansage entfällt (nur die Art im Log, nie Inhalt)."""
    if not _state["on"]:
        return False
    logger.info("[v5-still] keine eigene Ansage art=%s", what)
    return True


def _env_s(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return v if v >= 0 else default


def min_silence_s() -> float:
    """VOICEHOOK_V5_MIN_SILENCE_S, Standard 0,3 s."""
    return _env_s("VOICEHOOK_V5_MIN_SILENCE_S", DEFAULT_MIN_SILENCE_S)


def commit_timeout_s(*, interim_pending: bool = True) -> float:
    """VOICEHOOK_V5_COMMIT_TIMEOUT_S, Standard 0,6 s. Ohne offenes Interim (interim_pending=False):
    VOICEHOOK_V5_COMMIT_FAST_S, Standard 0,05 s."""
    if not interim_pending:
        return _env_s("VOICEHOOK_V5_COMMIT_FAST_S", DEFAULT_COMMIT_FAST_S)
    return _env_s("VOICEHOOK_V5_COMMIT_TIMEOUT_S", DEFAULT_COMMIT_TIMEOUT_S)
