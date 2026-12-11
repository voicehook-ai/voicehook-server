"""LLM-Fehler beenden nie den Call (Prod-Vorfall 20.10.2026, Raum tide-rapid-signal-T9LV).

Gemini-Prepay-Guthaben leer -> jede Delta-Antwort scheiterte mit 402 (retryable=False).
livekit-agents 1.8.3 (voice/agent_session.py `AgentSession._on_error`) zählt
unrecoverable LLM-Fehler und schließt die Session ab dem
`max_unrecoverable_errors + 1`-ten (Default 3, also beim 4.) mit CloseReason.ERROR;
ein RealtimeModelError (Live-Modus) schließt sogar sofort. CallGuard macht daraus
`call_end session_close:error`, der Worker verlässt den Raum, der Mensch fliegt raus.

Hier:
- `KeepAliveSession`: AgentSession, deren `_on_error` LLM- und Realtime-Fehler nie
  zum Schließen zählt (STT/TTS unverändert). Ein Fehlschlag bleibt ein verlorener
  Turn, der nächste Turn fragt das LLM wieder.
- `LLMFailureGuard`: hängt an session "error". Bei unrecoverable LLM-Fehler spricht
  Delta einen festen, wechselnden Satz per session.say (TTS getrennt vom LLM),
  gedrosselt, aber nur ohne verbundenen Agenten: arbeitet ein Agent (Bridge/MCP), bleibt
  Delta still, der Agent spricht weiter (Produktentscheidung 04.11.: keine Störungsmeldung, wenn der
  Agent noch arbeitet); 402/RESOURCE_EXHAUSTED loggt genau einmal je Call `[llm-billing]` auf
  ERROR. Nur Metadaten (Status, Fehlerklasse, Raum), nie Gesprächs- oder Fehlerinhalte.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from livekit.agents import AgentSession

from . import lang as call_lang

logger = logging.getLogger("voicehook.llmguard")

FALLBACK_MIN_INTERVAL_S = 30.0  # höchstens ein Hinweissatz je 30 s, nie bei jedem Turn

FALLBACK_SOLO_DE = (
    "Ich habe gerade technische Probleme mit meinem Sprachmodell. Versuch es gleich noch einmal.",
    "Mein Sprachmodell hakt gerade. Ich bleibe im Call, frag mich gleich noch einmal.",
    "Ich kann gerade nicht antworten, mein Sprachmodell streikt. Der Call bleibt offen.",
)
FALLBACK_SOLO_EN = (
    "I'm having technical trouble with my language model right now. Please try again in a moment.",
    "My language model is acting up. I'm staying in the call, ask me again in a moment.",
    "I can't answer right now, my language model is down. The call stays open.",
)


def is_llm_error(error: Any) -> bool:
    """LLMError (Pipeline) oder RealtimeModelError (Live): beide über `type`."""
    return getattr(error, "type", None) in ("llm_error", "realtime_model_error")


def status_code(exc: Any) -> int | None:
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def is_billing_error(exc: Any) -> bool:
    """402 (Prepay leer) oder RESOURCE_EXHAUSTED (Kontingent). Prüft nur Code/Kennwort."""
    if status_code(exc) == 402:
        return True
    try:
        text = f"{getattr(exc, 'message', '')} {getattr(exc, 'body', '')}"
    except Exception:  # noqa: BLE001
        return False
    return "RESOURCE_EXHAUSTED" in text or "credits are depleted" in text


class KeepAliveSession(AgentSession):
    """AgentSession, die an LLM-Fehlern nie schließt (Produktentscheidung 20.10.: "darf NIE den Call
    beenden"). Überschreibt das private `_on_error` von livekit-agents 1.8.3; der Test
    test_llm_keepalive prüft gegen die echte Session, dass das weiter greift."""

    # Power-Modus im Private Mode (power.py): STT-/TTS-Fehler der lokalen Teile schließen nie, es gibt
    # dort keinen Cloud-Rückfall; der Schalter meldet "fehler", die Seite entscheidet. Standard aus.
    power_private_active = False

    def _on_error(self, error: Any) -> None:
        if is_llm_error(error):
            return  # nie zählen, nie schließen; Hinweis + Alarm macht LLMFailureGuard
        if self.power_private_active and getattr(error, "type", None) in ("stt_error", "tts_error"):
            return
        super()._on_error(error)


class LLMFailureGuard:
    """Je Call eine Instanz. `on_error` an session.on("error") hängen."""

    def __init__(self, session: Any, *, room: str = "", live: bool = False,
                 has_agent: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic,
                 min_interval: float = FALLBACK_MIN_INTERVAL_S) -> None:
        self._session = session
        self._room = room
        self._live = live
        self._has_agent = has_agent
        self._clock = clock
        self._min_interval = min_interval
        self._last_say: float | None = None
        self._n_said = 0
        self.billing_alerted = False
        self.failures = 0

    def attach(self) -> LLMFailureGuard:
        self._session.on("error", self.on_error)
        return self

    def on_error(self, ev: Any) -> None:
        error = getattr(ev, "error", None)
        if not is_llm_error(error) or getattr(error, "recoverable", False):
            return  # recoverable = livekit versucht es selbst nochmal
        try:
            self._handle(getattr(error, "error", None))
        except Exception as e:  # noqa: BLE001 — Fehlerpfad darf nie selbst den Call reißen
            logger.warning("[llm-error] guard failed: %s", type(e).__name__)

    def _handle(self, exc: Any) -> None:
        self.failures += 1
        code = status_code(exc)
        kind = type(exc).__name__
        if is_billing_error(exc) and not self.billing_alerted:
            self.billing_alerted = True
            logger.error("[llm-billing] LLM-Guthaben/Kontingent erschöpft room=%s status=%s error=%s "
                         "(Call bleibt offen, Delta spricht Hinweissatz)", self._room, code, kind)
        else:
            logger.warning("[llm-error] room=%s status=%s error=%s failures=%d (Call bleibt offen)",
                           self._room, code, kind, self.failures)
        self._maybe_say()

    def agent_connected(self) -> bool:
        agent = False
        with contextlib.suppress(Exception):
            agent = bool(self._has_agent())
        return agent

    def fallback_sentence(self) -> str:
        pool = FALLBACK_SOLO_EN if call_lang.is_en() else FALLBACK_SOLO_DE
        return pool[self._n_said % len(pool)]

    def _maybe_say(self) -> None:
        if self._live:
            return  # Live: Realtime-Modell ist die Stimme, ohne es gibt es kein TTS für say()
        if self.agent_connected():
            return  # Agent arbeitet und spricht selbst: keine Störungsmeldung (Produktentscheidung 04.11.)
        now = self._clock()
        if self._last_say is not None and now - self._last_say < self._min_interval:
            return
        text = self.fallback_sentence()
        self._last_say = now
        self._n_said += 1
        self._session.say(text, allow_interruptions=True, add_to_chat_ctx=False)


__all__ = ["KeepAliveSession", "LLMFailureGuard", "is_billing_error", "is_llm_error"]
