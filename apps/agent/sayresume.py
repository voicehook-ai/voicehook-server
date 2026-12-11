"""Abgerissene operator.say nach einem Handover ab Satzanfang nachholen (Karte 135).

Vorfall 22.10.2026 13:27:58 orbit-prime-brisk-57DM: sieben Deploys an einem Tag, der zweite
während eines Calls stoppte die noch drainende Farbe hart (voicehook-release clear_color),
Delta riss mitten im Satz ab, der übernehmende Delta wusste nichts davon.

Der Slot-Pool (infra/systemd/voicehook-release) macht den harten Stopp selten. Bleibt er nötig
(alle Slots belegt, oder ein Absturz mit Redispatch), gilt:

  sprechender Delta   Inflight.start/audio/done: laufende say (seq, Text, Besitzer) und die
                      gesprochenen Zeichen bis zum letzten sicher gehörten Satzanfang in
                      callstate (Teil PART). Fortschritt aus den hörbaren Frames am Audio-
                      Ausgang (Playout, nicht Transkript) mal CHARS_PER_S, bewusst unter der
                      echten Sprechrate: lieber einen gehörten Satz doppelt als einen ungehörten
                      verlieren. Geschrieben wird nur beim Start, an Satzanfängen und am Ende.
  übernehmender Delta arm(): sobald kein alter Delta mehr im Raum ist (sofort oder beim
                      participant_disconnected des abgelösten), Stand lesen, resume_from() ->
                      Rest ab dem Anfang des abgebrochenen Satzes (relay.resume_rest), vorne in
                      die Queue mit der alten seq und dem alten Besitzer. Erst danach sichert er
                      selbst (der alte könnte bis zum SIGKILL noch schreiben).

Nur Normal-Modus: Live formuliert selbst und spricht abgebrochene says nie nach (relay, 02.10.).
Datenschutz: der Text liegt nur in callstate (Call-Ende löscht den Raum, KEEP_S); ins Log kommen
nur Metadaten (seq, Länge).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("voicehook.sayresume")

PART = "say_inflight"
CHARS_PER_S = 11.0    # relay.say_speech_s schätzt ~14 Zeichen/s; darunter = konservativ
MAX_AGE_S = 180.0     # älterer Stand: der Call ist längst weiter, nichts nachholen


def spoken_estimate(text: str, played_s: float, rate: float = CHARS_PER_S) -> int:
    """Untere Schätzung der gesprochenen Zeichen nach played_s s hörbarem Audio."""
    return max(0, min(len(text or ""), int(max(0.0, played_s) * rate)))


def _rest(text: str, spoken_chars: int) -> str:
    from .relay import resume_rest  # noqa: PLC0415  relay importiert dieses Modul nicht

    return resume_rest(text, text[:spoken_chars])


def sentence_start(text: str, spoken_chars: int) -> int:
    """Index des Satzanfangs, in dem nach spoken_chars Zeichen abgebrochen wurde."""
    if spoken_chars <= 0:
        return 0
    rest = _rest(text, spoken_chars)
    if not rest:
        return len(text)
    i = text.rfind(rest)
    return i if i >= 0 else 0


class Inflight:
    """Laufende operator.say eines Deltas, gespiegelt über `persist` (callstate.Saver.put)."""

    def __init__(self, persist: Callable[[Any], None], *, wall: Callable[[], float] = time.time,
                 rate: float = CHARS_PER_S) -> None:
        self._persist = persist
        self._wall = wall
        self._rate = rate
        self._cur: dict | None = None
        self._played = 0.0

    def _put(self) -> None:
        try:
            self._persist(None if self._cur is None else {**self._cur, "at": self._wall()})
        except Exception as e:  # noqa: BLE001  nie den Call stören
            logger.debug("[say-resume] persist: %s", type(e).__name__)

    def start(self, seq: object, owner: str | None, text: str) -> None:
        self._cur = {"seq": seq, "owner": owner, "text": text, "spoken": 0}
        self._played = 0.0
        self._put()

    def audio(self, duration: float) -> None:
        cur = self._cur
        if cur is None or duration <= 0:
            return
        self._played += duration
        s = sentence_start(cur["text"], spoken_estimate(cur["text"], self._played, self._rate))
        if s > cur["spoken"]:
            cur["spoken"] = s
            self._put()

    def done(self) -> None:
        if self._cur is None:
            return
        self._cur = None
        self._put()


def resume_from(snap: Any, now: float | None = None,
                max_age: float = MAX_AGE_S) -> tuple[str, object, str | None] | None:
    """(Rest ab Satzanfang, seq, Besitzer) aus einem gesicherten Stand, sonst None."""
    if not isinstance(snap, dict):
        return None
    text, spoken, at = snap.get("text"), snap.get("spoken"), snap.get("at")
    if not isinstance(text, str) or not text.strip() or isinstance(spoken, bool) \
            or not isinstance(spoken, int) or not isinstance(at, (int, float)):
        return None
    now = time.time() if now is None else now
    if now - at > max_age:
        return None
    rest = _rest(text, max(0, min(spoken, len(text))))
    if not rest:
        return None
    owner = snap.get("owner")
    return rest, snap.get("seq"), owner if isinstance(owner, str) and owner else None


def _agents(room: Any) -> set[str]:
    out: set[str] = set()
    for p in (getattr(room, "remote_participants", None) or {}).values():
        if getattr(p, "kind", None) in (4, "AGENT") or str(getattr(p, "kind", "")).endswith("AGENT"):
            out.add(str(getattr(p, "identity", "")))
    return out


def arm(room: Any, takeover: str, *, load: Callable[[], Any],
        resume: Callable[[str, object, str | None], None], enable: Callable[[], None],
        now: Callable[[], float] = time.time) -> None:
    """Sobald der abgelöste Delta (`takeover`) nicht mehr im Raum ist: Stand lesen, `enable`
    (eigenes Sichern), dann nachholen. Ohne alten Delta sofort. Nie werfen."""
    fired = {"done": False}

    def _go() -> None:
        if fired["done"]:
            return
        fired["done"] = True
        got = None
        try:
            got = resume_from(load(), now())  # erst lesen, dann selbst sichern (überschreibt den Stand)
        except Exception as e:  # noqa: BLE001
            logger.warning("[say-resume] load: %s", type(e).__name__)
        try:
            enable()  # vor resume: auch die nachgeholte say wird gesichert
        except Exception as e:  # noqa: BLE001
            logger.debug("[say-resume] enable: %s", type(e).__name__)
        if got is None:
            return
        text, seq, owner = got
        try:
            resume(text, seq, owner)
            logger.info("[say-resume] seq=%s len=%d ab Satzanfang nachgeholt", seq, len(text))
        except Exception as e:  # noqa: BLE001
            logger.warning("[say-resume] resume: %s", type(e).__name__)

    if not takeover or takeover not in _agents(room):
        _go()
        return

    def _left(p: Any) -> None:
        if str(getattr(p, "identity", "")) == takeover:
            _go()

    try:
        room.on("participant_disconnected", _left)
    except Exception:  # noqa: BLE001
        _go()
