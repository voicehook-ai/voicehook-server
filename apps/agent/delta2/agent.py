"""Delta 2 Agent: ein Modellaufruf je Nutzer-Turn. Fester Kern als Instruktion (cachebar), Lageblock nur für diesen
Turn hinter dem Verlauf, ein Werkzeug ask_agent. Keine Nachfilter: was das Modell sagt, wird gesprochen."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from livekit.agents import Agent, llm
from livekit.agents.llm import StopResponse, function_tool

from .prompt import core, situation
from .state import Agent as CallAgent
from .state import CallState

logger = logging.getLogger("voicehook.delta2")

NAMES_SPOKEN_MAX = 4   # „Wen soll ich fragen“: so viele Namen gesprochen, darüber die Anzahl

Route = Callable[[str, str], Awaitable[CallAgent | None]]   # (Ziel, Frage) -> Empfänger | None (Review #978)


class Delta2(Agent):
    def __init__(self, state: CallState, route: Route, *, en: bool = False,
                 decide_voice: Callable[[str], str | None] | None = None,
                 lang_voice: Callable[[str], bool] | None = None) -> None:
        super().__init__(instructions=core(en))
        self.state = state
        self._route = route
        self._en = en
        self._decide_voice = decide_voice   # decisions.Hub.voice: Entscheiden per Sprache (fester Satz, kein Modell)
        self._lang_voice = lang_voice       # „sprich Deutsch“: Sprachwechsel im Code (langvoice.py), kein Modell

    async def set_lang(self, en: bool) -> None:
        """Sprachwechsel im Call: fester Kern, Lageblock und feste Sätze ab dem nächsten Turn in der neuen Sprache."""
        self._en = en
        await self.update_instructions(core(en))

    def _keep_user_message(self, new_message: llm.ChatMessage) -> None:
        """Der Satz der Person bleibt im Verlauf (wie relay.py), sonst fehlt beim nächsten Turn der Bezug."""
        try:
            self._chat_ctx.items.append(new_message)
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] verlauf nutzer-satz fehlt fehler=%s", type(e).__name__)

    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
        if self._lang_voice is not None:
            hit = False
            try:
                hit = self._lang_voice(getattr(new_message, "text_content", "") or "")
            except Exception as e:  # noqa: BLE001  Erkennung kaputt: normaler Turn, das Modell antwortet
                logger.warning("[delta2] sprachbefehl fehler=%s", type(e).__name__)
            if hit:   # der feste Satz kommt aus langvoice (neue Sprache, neue Stimme)
                self._keep_user_message(new_message)
                raise StopResponse()
        # „Ja zu Nummer zwei“: das Board entscheidet im Code (Owner-Prüfung voiceauth), Delta sagt den festen Satz
        # wie im alten Worker (_decision_voice), kein Modellaufruf (Vergleichskarte „Entscheiden per Sprache“)
        if self._decide_voice is not None:
            sentence = None
            try:
                sentence = self._decide_voice(getattr(new_message, "text_content", "") or "")
            except Exception as e:  # noqa: BLE001
                # nie frei weiterreden, als wäre gesetzt (Zweitreview 2c Punkt 6): fester Satz, kein Modellaufruf
                logger.warning("[delta2] sprach-entscheidung fehler=%s", type(e).__name__)
                sentence = ("I couldn't set that safely, please click on the card." if self._en else
                            "Das konnte ich nicht sicher setzen, bitte auf der Karte klicken.")
            if sentence:
                logger.info("[delta2] sprach-entscheidung angewendet")
                self._keep_user_message(new_message)
                self.session.say(sentence)
                raise StopResponse()
        # Lageblock nur für diesen Turn (turn_ctx ist die Kopie dieser Antwort): der Verlauf bleibt schlank
        turn_ctx.add_message(role="system", content=situation(self.state, en=self._en))

    @function_tool
    async def ask_agent(self, to: str, question: str) -> None:
        """Frage oder Auftrag der Person an einen Agenten im Call weitergeben.

        Args:
            to: Name des Agenten (wie im Lageblock), der zuständig ist oder am ehesten passt.
            question: Die Frage oder der Auftrag in den Worten der Person, vollständig.
        """
        target = await self._route(to, question)
        who = target.name if target is not None else None
        guest = None if who else self.state.find_agent(to, owner=False)
        own = [a.name for a in self.state.agents.values() if a.owner_agent]   # nie Gäste (#963 F8)
        # gesprochen: bis 4 Namen, darüber sichtbar gekürzt mit Anzahl (Review #967; 13 Heads sind zu lang)
        if len(own) > NAMES_SPOKEN_MAX:
            rest = len(own) - NAMES_SPOKEN_MAX
            names = ", ".join(own[:NAMES_SPOKEN_MAX]) + (f" or {rest} more" if self._en else f" oder {rest} weitere")
        else:
            names = ", ".join(own)
        ask = (f" Who should I ask: {names}?" if self._en else f" Wen soll ich fragen: {names}?") if names else ""
        if target is not None and not self.state.reachable(target.identity):
            # Lebenszeichen fehlt (operator.alive): ehrlich sagen, die Frage liegt trotzdem bei ihm (Abgleich #971)
            line = (f"I've passed it to {who}, but {who} is not reachable right now, so the answer may take a while."
                    if self._en else
                    f"Ich habe es {who} hingelegt, aber {who} ist gerade nicht erreichbar, die Antwort kann dauern.")
        elif who:
            line = f"I'll ask {who}." if self._en else f"Ich frage {who}."
        elif guest is not None:
            # Produktentscheidung 12.11.: Heads treten immer mit Schlüssel bei; ohne ist ein Agent Gast und bekommt keine Fragen.
            # Den Grund sagen statt „erreiche ich nicht“ (Call keen-solid-onyx-EBT5, Karte XXXXXXXX).
            line = (f"{guest.name} is a guest in this call, without your key. I don't pass questions to guests. "
                    f"{guest.name} has to rejoin with the key."
                    if self._en else
                    f"{guest.name} ist als Gast im Call, ohne deinen Schlüssel. Gästen gebe ich keine Fragen weiter. "
                    f"{guest.name} muss mit Schlüssel neu beitreten.") + ask
        else:
            line = (f"I couldn't reach {to}." if self._en else f"{to} erreiche ich gerade nicht.") + ask
        logger.info("[delta2] weitergabe ok=%s grund=%s q_len=%d", bool(who),
                    "ok" if who else "gast" if guest is not None else "kein_ziel", len(question or ""))
        self.session.say(line)
        raise StopResponse()   # kein zweiter Modellaufruf: der Satz ist gesagt
