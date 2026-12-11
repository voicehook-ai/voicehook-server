"""Delta 2: Call-Sprache und Stimme im laufenden Call (Block 2, Vergleichskarte delta.lang / delta.voice).

Gleiche Regeln wie im alten Worker, gleiche Bausteine:
- Sprache (langswitch.py): Umschalter der Seite (TOPIC_LANG {lang} | {get: true}, nur Menschen) oder ein kurzer
  Sprachbefehl ("sprich Deutsch", parse_lang erkennt die Phrase im Code, kein Modellurteil). Geschrieben wird
  vh.lang in die Raum-Metadaten; room_metadata_changed wendet an: STT, Stimme, fester Kern des Modells,
  ein fester Bestätigungssatz in der neuen Sprache, Stand an die Menschen ({lang, via, ready}).
- Stimme (deltavoice.py): Wahl der Seite (TOPIC_VOICE {voice}, nur Menschen) stellt Deltas TTS ab dem nächsten
  Satz um, Antwort delta.voice.ack {voice, ok} an den Wählenden, die Wahl steht als Attribut vh.delta_voice am
  Menschen (überlebt Worker-Wechsel) und wird beim Start und bei jeder Attribut-Änderung übernommen.
  Delta 2 spricht nur Google-Stimmen: eine eigene Stimme (self-…) wird sichtbar abgelehnt (ack ok=false, Log),
  nie still auf eine andere Stimme gelegt.
Logs ohne Inhalte, nur Sprache, Weg und Stimmname.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .. import deltavoice, selfhost_tts
from .. import lang as call_lang
from ..langswitch import TOPIC_LANG, LangSwitch, confirm_sentence, parse_lang

logger = logging.getLogger("voicehook.delta2")

TOPIC_VOICE = deltavoice.TOPIC_VOICE
TOPIC_VOICE_ACK = "delta.voice.ack"

Publish = Callable[..., Awaitable[bool]]   # (topic, payload, to) -> ok


def lang_cmd(text: str | None) -> str | None:
    """Sprachbefehl im Nutzer-Satz -> "de" | "en" | None. Anrede ("Delta, …") zählt nicht mit; eine Frage bleibt
    eine Frage (strip_address nimmt das Fragezeichen mit), wie worker._lang_cmd."""
    from ..delta_turn import strip_address

    if not isinstance(text, str):
        return None
    rest = strip_address(text) or text
    return parse_lang(rest + ("?" if "?" in text and "?" not in rest else ""))


def failed_sentence(lang: str) -> str:
    """Fester Satz in der ALTEN Sprache, wenn der Sprachwechsel nicht geschrieben werden konnte."""
    return ("I couldn't switch the language just now, please try again in a moment." if lang == call_lang.EN else
            "Die Sprache konnte ich gerade nicht umstellen, bitte versuch es gleich noch einmal.")


def _data(pkt: Any) -> dict | None:
    try:
        data = json.loads(bytes(pkt.data).decode("utf-8") or "{}")
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


class LangVoice:
    """Ein Raum, ein Job. `write_meta(meta)` schreibt die Raum-Metadaten, `persist(p, attrs)` die Attribute eines
    Menschen (beides Server-API im Worker), `publish(topic, payload, to)` sendet Datenpakete."""

    def __init__(self, room: Any, *, publish: Publish, write_meta: Callable[[str], Awaitable[object]],
                 persist: Callable[[Any, dict], Awaitable[None]], is_human: Callable[[Any], bool]) -> None:
        self.room = room
        self._publish = publish
        self._persist = persist
        self._is_human = is_human
        self.session: Any = None
        self.agent: Any = None
        self.voice_cur: str | None = None   # was die TTS gerade spricht (None = Start-Stimme)
        self.switch = LangSwitch(room, write=write_meta, apply=self._apply, current=call_lang.current())

    def attach(self, session: Any, agent: Any) -> None:
        self.session, self.agent = session, agent

    def humans(self) -> list[str]:
        return [p.identity for p in (getattr(self.room, "remote_participants", None) or {}).values()
                if self._is_human(p)]

    # ---- Sprache ----
    async def publish_lang(self, to: list[str] | None = None, via: str = "", ready: bool = False) -> None:
        """ready=True: STT, Stimme und Kern stehen auf der Sprache; die Seite hebt erst dann ihre Sperre auf."""
        ids = to if to is not None else self.humans()
        if not ids:
            return
        body: dict = {"lang": call_lang.current(), "via": via}
        if ready:
            body["ready"] = True
        await self._publish(TOPIC_LANG, body, ids)

    async def _apply(self, new: str) -> None:
        from ..voice import switch_voice

        call_lang.set_current(new)
        logger.info("[delta2] sprache=%s (im Call umgestellt)", new)
        s = self.session
        if s is not None:
            switch_voice(getattr(s, "stt", None), getattr(s, "tts", None), new)
            self.voice_cur = None   # switch_voice setzt Stimme und Sprache neu (gewählter Sprecher bleibt)
        if self.agent is not None:
            await self.agent.set_lang(new == call_lang.EN)
        if s is not None:
            with contextlib.suppress(Exception):
                s.say(confirm_sentence(new), allow_interruptions=True)
        await self.publish_lang(via="switch", ready=True)

    async def on_lang_packet(self, pkt: Any) -> None:
        p = getattr(pkt, "participant", None)
        if p is None or not self._is_human(p):
            logger.info("[delta2] delta.lang ignoriert grund=kein_mensch")
            return
        data = _data(pkt)
        if data is None:
            return
        if data.get("get") is True:
            await self.publish_lang([p.identity])
            return
        if not await self.switch.request(data.get("lang"), "ui"):
            await self.publish_lang([p.identity], via="failed")   # Seite zeigt „ab nächstem Call“
            return
        await self.publish_lang([p.identity], via="ack", ready=True)

    def voice_command(self, text: str) -> bool:
        """Sprachbefehl erkannt -> True (kein Modellaufruf). Gleiche Sprache: nur der feste Satz."""
        new = lang_cmd(text)
        if new is None:
            return False
        logger.info("[delta2] sprachbefehl -> %s", new)
        if new == self.switch.applied:
            if self.session is not None:
                with contextlib.suppress(Exception):
                    self.session.say(confirm_sentence(new), allow_interruptions=True)
            return True
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._voice_switch(new))
        return True

    async def _voice_switch(self, new: str) -> None:
        """Sprachbefehl umsetzen. Scheitert das Schreiben, hört die Person einen festen Satz in der alten Sprache
        (Review #985 P1: nach StopResponse blieb es sonst still)."""
        ok = False
        try:
            ok = await self.switch.request(new, "voice")
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] sprachbefehl umstellen fehler=%s", type(e).__name__)
        if ok:
            return
        logger.info("[delta2] sprachbefehl gescheitert -> %s, fester satz", new)
        if self.session is not None:
            with contextlib.suppress(Exception):
                self.session.say(failed_sentence(call_lang.current()), allow_interruptions=True)

    # ---- Stimme ----
    def _set_voice(self, short: str) -> None:
        """Wahl anwenden: Deltas TTS spricht ab dem nächsten Satz den Sprecher in der Call-Sprache."""
        from ..solo import apply_voice
        from ..voice import session_voice

        deltavoice.set_chosen(short)
        tts = getattr(self.session, "tts", None) if self.session is not None else None
        self.voice_cur = apply_voice(tts, session_voice(), self.voice_cur)

    def on_voice_packet(self, pkt: Any) -> None:
        p = getattr(pkt, "participant", None)
        if p is None or not self._is_human(p):
            logger.info("[delta2] delta.voice ignoriert grund=kein_mensch")
            return
        data = _data(pkt)
        raw = str((data or {}).get("voice") or "")[:40]
        short = deltavoice.parse(data.get("voice")) if data is not None else None
        if short is not None and selfhost_tts.is_short(short):
            logger.info("[delta2] stimme abgelehnt grund=eigene_stimme_nicht_in_delta2")
            short = None
        if short is None:
            logger.info("[delta2] stimme ungültig, abgelehnt")
            self._ack(p, raw, False)
            return
        try:
            self._set_voice(short)
        except Exception as e:  # noqa: BLE001  ohne Umstellung spricht die alte Stimme weiter, und die Seite weiß es
            logger.warning("[delta2] stimme tts fehler=%s", type(e).__name__)
            self._ack(p, raw, False)
            return
        logger.info("[delta2] stimme=%s", deltavoice.chosen() or deltavoice.default_short())
        self._ack(p, raw, True)
        attrs = {deltavoice.ATTR: deltavoice.attr_value(short)}
        if (getattr(p, "attributes", None) or {}).get(deltavoice.ATTR) != attrs[deltavoice.ATTR]:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self._persist(p, attrs))

    def _ack(self, p: Any, voice: str, ok: bool) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(
                self._publish(TOPIC_VOICE_ACK, {"voice": voice, "ok": ok}, [p.identity]))

    def sync_voice(self) -> None:
        """Wahl aus dem Attribut der Menschen übernehmen (Start, Attribut-Änderung, Worker-Wechsel)."""
        people = list((getattr(self.room, "remote_participants", None) or {}).values())
        short = deltavoice.pick_from_people(people, self._is_human)
        if short is None or selfhost_tts.is_short(short):
            return
        if (deltavoice.chosen() or "") == (short if short != deltavoice.default_short() else ""):
            return
        with contextlib.suppress(Exception):
            self._set_voice(short)
            logger.info("[delta2] stimme aus attribut=%s", short)
