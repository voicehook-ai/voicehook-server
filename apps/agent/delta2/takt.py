"""Delta 2: Status-Takt (Block 2, Vergleichskarte delta.takt, Regler „Delta gibt Statusupdates“).

Die Logik bleibt statustakt.StatusTakt (Stufen, Modi, Frische, eine Info je Ansage, Bestätigungssätze); hier nur
die Verdrahtung für Delta 2:
- Regler der Seite (TOPIC_TAKT {stage} | {every_min} | {every_sec} | {get: true}): nur Menschen, gilt sofort für den
  Rest des Calls, Stand an die Menschen ({stage, every_min, every_sec, user_set, active[, via]}). Ein Klick, der den
  Takt ändert, bekommt einen festen Bestätigungssatz (nicht in der Stille).
- Sprachbefehl („Updates aus“, „jede Minute“; parse_takt im Code, kein Modellurteil): fester Bestätigungssatz,
  kein Modellaufruf, der Regler der Seite folgt (via=voice).
- Quelle: Board und Aktivität NUR eigener Agenten (vh.owner_agent=1). Gast-Zeilen bleiben Daten im Lageblock und
  werden nie von sich aus angesagt (Delta 2: Gäste sprechen nie durch Delta, #963 F6).
- Ansage nur in einer echten Pause (Person still >= quiet_s, keine offene Antwort, Delta hört zu), nie wenn
  niemand zuhört (CallState.silent), nie während einer laufenden Takt-Ansage. Delta formuliert die eine Info in
  einem Satz (generate_reply mit statustakt.say_instruction); eine einzelne neue Entscheidung: fester Satz. Hört ein
  Gast zu, nie der Inhalt: nur „Es gibt Neuigkeiten von X.“ (Review #988).
- Nicht übernommen: die einmalige Takt-Frage am Anfang (seit dem 1-Minuten-Default auch im alten Worker aus,
  VOICEHOOK_STATUS_TAKT_ASK) und die Nachfrage beim Agenten (operator.status_request): Delta 2 hat das Board jedes
  Agenten im Lageblock und fragt per ask_agent.
Logs ohne Inhalte der Zeilen.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .. import statustakt as stk

logger = logging.getLogger("voicehook.delta2")

TOPIC_TAKT = stk.TOPIC_TAKT


def news_sentence(who: str | None) -> str:
    """Fester Hinweis statt Inhalt, solange ein Gast zuhört."""
    from .. import lang as call_lang

    if call_lang.is_en():
        return f"There's news from {who}." if who else "There's news from your agent."
    return f"Es gibt Neuigkeiten von {who}." if who else "Es gibt Neuigkeiten von deinem Agenten."


class Takt:
    def __init__(self, room: Any, *, publish: Callable[..., Awaitable[bool]], is_human: Callable[[Any], bool],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.room = room
        self._publish = publish
        self._is_human = is_human
        self._clock = clock
        self.t = stk.StatusTakt(clock, ask=False)
        self.session: Any = None
        self.st: Any = None
        self.handle: Any = None          # laufende Takt-Ansage
        self.kind: str | None = None
        self.quiet_since: float | None = clock()   # Person still seit (None = spricht gerade)
        self.turn_at: float | None = None       # letzter Nutzer-Turn
        self.reply_at: float | None = None      # letzte Antwort von Delta
        self.started = clock()

    def attach(self, session: Any, st: Any) -> None:
        self.session, self.st = session, st

    # ---- Eingänge (nur eigene Agenten) ----
    def _own(self, sender: str) -> bool:
        ag = self.st.agents.get(sender) if self.st is not None else None
        return ag is not None and bool(ag.owner_agent)

    def on_board(self, sender: str, data: dict) -> None:
        if self._own(sender):
            self.t.on_board(data, op=sender, who=self.st.name_of(sender))

    def on_activity(self, sender: str, data: dict) -> None:
        lines = data.get("lines") if isinstance(data, dict) else None
        if self._own(sender) and isinstance(lines, list):
            self.t.on_activity([str(x) for x in lines if isinstance(x, str)], op=sender, who=self.st.name_of(sender))

    def on_said(self, text: str) -> None:
        """Agent hat selbst etwas gesagt: keine Doppelung durch den Takt (OPERATOR_SAID_S)."""
        self.t.on_operator_said(text)

    def forget(self, identity: str) -> None:
        self.t.forget(identity)

    def user_state(self, new: str) -> None:
        now = self._clock()
        if new == "speaking":
            self.quiet_since = None
            self.abort("barge_in")
        elif self.quiet_since is None:
            self.quiet_since = now

    def user_turn(self) -> None:
        self.turn_at = self._clock()

    def replied(self) -> None:
        self.reply_at = self._clock()

    # ---- Stand an die Seite ----
    def _humans(self) -> list[str]:
        return [p.identity for p in (getattr(self.room, "remote_participants", None) or {}).values()
                if self._is_human(p)]

    async def publish_state(self, to: list[str] | None = None, via: str | None = None) -> None:
        ids = to if to is not None else self._humans()
        if not ids:
            return
        state = self.t.state(active=True)
        if via:
            state["via"] = via
        await self._publish(TOPIC_TAKT, state, ids)

    def _publish_soon(self, via: str | None = None) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.publish_state(via=via))

    # ---- Regler und Sprache ----
    async def on_packet(self, pkt: Any) -> None:
        p = getattr(pkt, "participant", None)
        if p is None or not self._is_human(p):
            logger.info("[delta2] takt-regler ignoriert grund=kein_mensch")
            return
        try:
            data = json.loads(bytes(pkt.data).decode("utf-8") or "{}")
        except (ValueError, TypeError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            return
        if data.get("get") is True:
            await self.publish_state([p.identity])
            return
        before = (self.t.mode, self.t.pull)
        if "every_min" in data:
            ok, what = self.t.set_every(data.get("every_min")), "every_min"
        elif "every_sec" in data:
            ok, what = self.t.set_every_sec(data.get("every_sec")), "every_sec"
        else:
            stage = str(data.get("stage") or "").strip().lower()
            ok, what = self.t.set_stage(stage), f"stufe={stage}"
        if not ok:
            logger.info("[delta2] takt-regler ungültiger wert")
            return
        self.abort("umgestellt")
        logger.info("[delta2] takt-regler %s modus=%s", what, self.t.mode)
        if data.get("via") == "click" and (self.t.mode, self.t.pull) != before and not self._silent():
            self._say_fixed(self.t.confirm_line())
        await self.publish_state()

    def voice_command(self, text: str) -> bool:
        """„Updates aus“, „jede Minute“ …: True = erkannt (fester Satz, kein Modellaufruf)."""
        from ..delta_turn import strip_address

        if not isinstance(text, str):
            return False
        names = [a.name for a in self.st.agents.values() if a.name] if self.st is not None else []
        mode = stk.parse_takt(strip_address(text) or text, answer=self.t.answer_window(), names=names)
        if mode is None:
            return False
        self.t.set_mode(mode)
        self.abort("umgestellt")
        logger.info("[delta2] takt per sprache modus=%s", mode)
        self._say_fixed(self.t.confirm_line(mode))
        self._publish_soon("voice")
        return True

    # ---- Ansage ----
    def _silent(self) -> bool:
        return self.st is not None and self.st.silent()

    def _busy(self) -> bool:
        h = self.handle
        if h is None:
            return False
        done = getattr(h, "done", None)
        return not done() if callable(done) else False

    def pause(self) -> tuple[bool, str | None]:
        """Echte Sprechpause? (wie relay._takt_pause, ohne Operator-Warteschlange: Delta 2 spricht say sofort)."""
        s = self.session
        if self._busy():
            return False, "spricht_schon"
        if getattr(s, "agent_state", None) in ("speaking", "thinking"):
            return False, "delta_spricht"
        if getattr(s, "user_state", None) == "speaking" or self.quiet_since is None:
            return False, "nutzer_spricht"
        now = self._clock()
        last = max(x for x in (self.quiet_since, self.reply_at, self.started) if x is not None)
        if now - last < stk.quiet_s():
            return False, "pause_kurz"
        if self.turn_at is not None and (self.reply_at is None or self.reply_at < self.turn_at) \
                and now - self.turn_at < stk.AFTER_TURN_S:
            return False, "antwort_offen"
        return True, None

    def tick(self) -> None:
        """Je statustakt.POLL_S aus dem Worker."""
        if self.st is None or self.session is None:
            return
        self.t.on_presence(any(a.owner_agent for a in self.st.agents.values()))
        if self._silent():
            return
        ok, why = self.pause()
        own = [a for a in self.st.agents.values() if a.owner_agent]
        name = own[0].name if len(own) == 1 else None
        act = self.t.poll(pause=ok, name=name, wait_reason=why)
        if act is None or act.kind != "update":
            return
        if act.info is not None and act.info.kind == "decision" and len(act.infos or [act.info]) == 1:
            self._say_fixed(stk.decision_sentence(act.info.who), kind="update")   # nie den Fragetext
            return
        if self._guest_ear():
            # Gast hört zu (Review #988): Boards eigener Agenten sind Konto-Interna, nur ein fester Hinweis
            who = (act.info.who if act.info is not None else None) or name
            logger.info("[delta2] takt-ansage nur hinweis grund=gast_hoert_zu")
            self._say_fixed(news_sentence(who), kind="update")
            return
        try:
            self.handle = self.session.generate_reply(instructions=act.text)
            self.kind = "update"
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] takt-ansage fehler=%s", type(e).__name__)

    def _guest_ear(self) -> bool:
        """Ein Mensch ohne signiertes vh.owner=1 ist im Raum (fail-closed, auch das Telefon-Bein)."""
        return any(not h.owner for h in self.st.humans.values())

    def _say_fixed(self, line: str, kind: str = "bestaetigung") -> None:
        if not line or self.session is None:
            return
        with contextlib.suppress(Exception):
            self.handle = self.session.say(line, allow_interruptions=True, add_to_chat_ctx=False)
            self.kind = kind

    def abort(self, reason: str) -> None:
        if not self._busy():
            return
        h, self.handle = self.handle, None
        if self.kind == "update" and reason == "barge_in" and getattr(self.session, "agent_state", None) == "thinking":
            self.t.aborted_before_audio()   # noch kein Ton: die Info einmal neu vormerken
        logger.info("[delta2] takt-ansage abgebrochen grund=%s", reason)
        if reason != "barge_in":   # barge_in unterbricht LiveKit selbst
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
