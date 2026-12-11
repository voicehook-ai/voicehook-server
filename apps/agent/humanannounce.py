"""Kurze Ansage, wenn ein Mensch dem Call beitritt oder ihn verlässt (Produktentscheidung 22.10.2026).

Bisher sagte Delta nur Agenten an (worker.wire_join_announce, "<Label> ist jetzt im Call und
hört zu."); Menschen kamen und gingen nur als stiller Kontext-Eintrag (participants.join_event,
"Nicht vorlesen"). Jetzt, für Menschen:
  - Beitritt: "<Vorname> ist jetzt im Call." nur, wenn schon ein anderer Mensch da ist (der
    erste Mensch bzw. Raumersteller wird nie angesagt, er ist ja allein), nie für den
    Raumersteller selbst (auch nicht bei seiner Rückkehr), nie für einen zweiten Tab desselben
    Menschen (gleicher Name schon im Raum) und nie nach einem Reload (gleicher Name ging vor
    weniger als LEAVE_GRACE_S).
  - Verlassen: "<Vorname> hat den Call verlassen." erst nach LEAVE_GRACE_S (Reload/Netzwechsel
    hebt es auf), nur wenn noch ein Mensch zuhört und kein anderer Tab desselben Namens bleibt;
    nie für den Raumersteller.
  - Ohne bekannten Namen keine Ansage (zwei namenlose Gäste lassen sich nicht von zwei Tabs
    eines Menschen unterscheiden; lieber still als falsch).
  - Nie in einen laufenden Satz: es wird gewartet, bis niemand spricht (höchstens WAIT_S),
    danach reiht sich die kurze Ansage hinter die laufende Ausgabe ein (say unterbricht nicht).
  - Kein Rate-Limit (Produktentscheidung 23.10.): nur dieselbe Ansage nie zweimal hintereinander (gleicher
    Satz wie die letzte Menschen-Ansage, z. B. Flattern beim Reconnect); jede neue sofort.
Keine Inhalte im Log, nur Metadaten (Anzahl, Art).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from . import lang as call_lang
from .participants import human_name

logger = logging.getLogger("voicehook.humanannounce")

JOIN_DELAY_S = 4.0       # Zweit-Tab/Reload kurz abwarten, bevor ein Beitritt angesagt wird
LEAVE_GRACE_S = 20.0     # Verlassen erst danach ansagen; Rückkehr in der Frist = nichts
WAIT_S = 8.0             # solange jemand spricht, höchstens so lange warten


def first_name(p: Any) -> str | None:
    """Vorname (erstes Wort des Anzeigenamens), None ohne bekannten Namen."""
    nm = human_name(p)
    if not nm:
        return None
    return nm.split()[0] or None


def join_text(name: str) -> str:
    return f"{name} joined the call." if call_lang.is_en() else f"{name} ist jetzt im Call."


def leave_text(name: str) -> str:
    return f"{name} left the call." if call_lang.is_en() else f"{name} hat den Call verlassen."


class HumanAnnouncer:
    """Zustand je Worker-Job. `speak(text)` spricht (speak_notice), `speaking()` = gerade Rede."""

    def __init__(self, room: Any, *, is_human: Callable[[Any], bool], speak: Callable[[str], Any],
                 speaking: Callable[[], bool], clock: Callable[[], float] = time.monotonic) -> None:
        self.room = room
        self.is_human = is_human
        self.speak = speak
        self.speaking = speaking
        self.clock = clock
        self.creator: str | None = None          # Name des ersten Menschen (Raumersteller)
        self.creator_id: str | None = None
        self.left: dict[str, asyncio.Task] = {}  # Name -> laufende Verlassen-Ansage (Frist)
        self.joins: dict[str, asyncio.Task] = {}
        self.last_at: float | None = None
        self.last_text: str | None = None   # letzte Menschen-Ansage (nie zweimal hintereinander)
        for p in list((getattr(room, "remote_participants", None) or {}).values()):
            if self.is_human(p):
                self._note_creator(p)
                break

    def _note_creator(self, p: Any) -> None:
        if self.creator_id is None:
            self.creator_id = getattr(p, "identity", None)
            self.creator = first_name(p)

    def _humans(self, *, without: str | None = None) -> list[Any]:
        return [p for p in (getattr(self.room, "remote_participants", None) or {}).values()
                if self.is_human(p) and getattr(p, "identity", None) != without]

    def _is_creator(self, p: Any, name: str | None) -> bool:
        return getattr(p, "identity", None) == self.creator_id or (name is not None and name == self.creator)

    def on_connected(self, p: Any) -> None:
        if not self.is_human(p):
            return
        others = self._humans(without=p.identity)
        if not others:
            self._note_creator(p)   # erster Mensch: nie ansagen
            return
        self._note_creator(others[0])
        name = first_name(p)
        if name is None or self._is_creator(p, name):
            return
        pending = self.left.pop(name, None)
        if pending is not None:     # Reload/Netzwechsel: weder Gehen noch Kommen ansagen
            pending.cancel()
            return
        if any(first_name(o) == name for o in others):   # zweiter Tab desselben Menschen
            return
        if name in self.joins:
            return
        self.joins[name] = self._spawn(self._join_later(p.identity, name))

    def on_disconnected(self, p: Any) -> None:
        if not self.is_human(p):
            return
        name = first_name(p)
        if name is None:
            return
        j = self.joins.pop(name, None)
        if j is not None:           # kam und ging gleich wieder (Tab zu): nichts ansagen
            j.cancel()
            return
        if self._is_creator(p, name):
            return                  # Raumersteller: weder Kommen noch Gehen ansagen
        if any(first_name(o) == name for o in self._humans(without=p.identity)):
            return                  # anderer Tab desselben Menschen bleibt
        if name not in self.left:
            self.left[name] = self._spawn(self._leave_later(name))

    def _spawn(self, coro: Any) -> asyncio.Task:
        return asyncio.get_running_loop().create_task(coro)

    async def _join_later(self, ident: str, name: str) -> None:
        try:
            await asyncio.sleep(JOIN_DELAY_S)
        finally:
            if self.joins.get(name) is asyncio.current_task():
                self.joins.pop(name, None)
        if ident not in (getattr(self.room, "remote_participants", None) or {}):
            return
        if not self._humans(without=ident):
            return
        await self._say(join_text(name), "join")

    async def _leave_later(self, name: str) -> None:
        try:
            await asyncio.sleep(LEAVE_GRACE_S)
        finally:
            if self.left.get(name) is asyncio.current_task():
                self.left.pop(name, None)
        if not self._humans():
            return                  # niemand mehr da, der es hören würde
        if any(first_name(o) == name for o in self._humans()):
            return
        await self._say(leave_text(name), "leave")

    async def _say(self, text: str, kind: str) -> None:
        waited = 0.0
        while self.speaking() and waited < WAIT_S:
            await asyncio.sleep(0.5)
            waited += 0.5
        if text == self.last_text:
            logger.info("[human-announce] %s skipped (dieselbe Ansage)", kind)
            return
        self.last_text = text
        self.last_at = self.clock()
        logger.info("[human-announce] %s", kind)
        with contextlib.suppress(Exception):
            self.speak(text)


def wire_human_announce(session: Any, room: Any, *, live: bool,
                        is_human: Callable[[Any], bool]) -> HumanAnnouncer:
    from .relay import speak_notice  # noqa: PLC0415

    def _speaking() -> bool:
        return (getattr(session, "user_state", None) == "speaking"
                or getattr(session, "agent_state", None) == "speaking")

    ann = HumanAnnouncer(room, is_human=is_human, speak=lambda t: speak_notice(session, t, live=live),
                         speaking=_speaking)

    def _guard(fn: Callable[[Any], None]) -> Callable[[Any], None]:
        def _h(p: Any) -> None:
            with contextlib.suppress(RuntimeError):   # keine laufende Loop (Worker endet)
                fn(p)
        return _h

    room.on("participant_connected", _guard(ann.on_connected))
    room.on("participant_disconnected", _guard(ann.on_disconnected))
    return ann
