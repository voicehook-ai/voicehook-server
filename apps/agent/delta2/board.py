"""Delta 2: Entscheidungs-Board, Board-Cache, Neustart-Zustand und Konto-Kanban, verdrahtet wie im bestehenden
Worker (worker.py). Befund Produktentscheidung 12.11. im Call keen-solid-onyx-EBT5: „Die Entscheidungen, die ich anklicke,
werden nicht abgeräumt.“ Ursache: Delta 2 (#963) erzeugte den Hub, gab ihm aber keine Pakete (delta.decide,
operator.decision_ack, operator.leave, Board-Pakete) und keine Teilnehmer-Ereignisse.

Wiederverwendet statt neu gebaut (nichts davon ist Deltas Sprachlogik): decisions.Hub, boardcache.BoardCache,
opvoice.SenderGate, worker._restore_call_state (callstate.py), kanban_live.KanbanLive mit Owner-Gate.
Bewusst nicht übernommen (Lücken im PR benannt): Kanban per Sprache (kanban_delta.KanbanVoice, Rückfragen per
Sprache), Leitsterne im Prompt, deltanotes (Regeln/Fakten der Operatoren), Fähigkeiten (abilities)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("voicehook.delta2")


def strict_voice_auth(room: Any, is_human: Callable[[Any], bool], speaker: str | None) -> tuple[bool, str]:
    """voiceauth.room_check plus: der Sprecher selbst trägt vh.owner=1. -> (erlaubt, Grund)."""
    from .. import voiceauth

    ok, why = voiceauth.room_check(room, is_human, speaker)
    if not ok:
        logger.info("[delta2] sprach-entscheidung abgelehnt grund=%s", why)
        return ok, why
    p = (getattr(room, "remote_participants", None) or {}).get(speaker)
    if p is None or not voiceauth.is_owner_attr(dict(getattr(p, "attributes", None) or {})):
        logger.info("[delta2] sprach-entscheidung abgelehnt grund=%s", voiceauth.NOT_OWNER)
        return False, voiceauth.NOT_OWNER
    return True, why


class VoiceTurn:
    """Entscheiden per Sprache je Nutzer-Turn. heard() je finalem STT-Segment mit der Identität, die es gesprochen
    hat (beim Transkribieren gemerkt, nicht erst zum Turn-Ende: follow_live_input kann den Eingang inzwischen
    umgeschaltet haben, Zweitreview 2c B3). decide() einmal je Turn: mehrere Sprecher -> kein Sprecher, der Hub
    lehnt ab; note_heard je Turn, damit „Stimmt nicht“ nur im nächsten Turn zurücknimmt (Zweitreview 2c B2)."""

    def __init__(self, hub: Any, mono: Callable[[], float] = time.monotonic) -> None:
        self.hub = hub
        self.mono = mono
        self.speakers: set = set()
        self.n = 0
        # Belege für answered_owner_voice (fRogiry6, Vertrag Team 20.11.), je Turn ab dem Sprechbeginn
        self.agent_speaking = False
        self.agent_quiet_at: float | None = None
        self.start: float | None = None      # epoch (Board-Uhr) des Sprechbeginns
        self.echo = True                     # bis zum belegten Sprechbeginn: als Echo werten (fail-closed)
        self.cards: dict = {}                # id -> decisions.shown_key der offenen Karten beim Sprechbeginn
        self.start_speaker: str | None = None  # verknüpfte Identität beim Sprechbeginn (Zweitreview F6)
        self.tainted = False                 # Segment nahe an Deltas Sprechen in diesem Turn (F3), haftet bis _info

    def heard(self, identity: str | None) -> None:
        self.speakers.add(identity)
        # Zweitreview F3: ein Segment, das während oder kurz nach Deltas Sprechen ankommt, kann Deltas eigener Satz
        # sein (Sprecherkennung schlug nicht an, STT schrieb trotzdem mit): der ganze Turn zählt nicht
        if self._near_agent():
            self.tainted = True

    def _near_agent(self) -> bool:
        from ..decisions import OWNER_VOICE_ECHO_S

        quiet = self.agent_quiet_at
        return self.agent_speaking or (quiet is not None and self.mono() - quiet < OWNER_VOICE_ECHO_S)

    def agent_state(self, new: str) -> None:
        """Deltas Sprechzustand: ein Turn, der währenddessen oder kurz danach beginnt, kann Echo sein."""
        if new == "speaking":
            self.agent_speaking = True
            self.echo = True                 # spricht Delta in einen laufenden Turn hinein: der ganze Turn zählt nicht
        elif self.agent_speaking:
            self.agent_speaking, self.agent_quiet_at = False, self.mono()

    def user_started(self, identity: str | None = None) -> None:
        """Sprechbeginn des Menschen (user_state speaking): Echo-Lage, Karten und verknüpfter Sprecher, wie sie jetzt
        stehen."""
        from ..decisions import shown_key

        echo = self._near_agent()
        if self.start is not None:           # zweiter Ansatz im selben Turn: Echo bleibt haften, Karten vom Beginn
            self.echo = self.echo or echo
            if identity != self.start_speaker:
                self.start_speaker = None    # anderer Eingang im selben Turn: Zuordnung unsicher
            return
        board = self.hub.board
        self.start, self.echo, self.start_speaker = board.wall(), echo, identity
        self.cards = {i.id: shown_key(i) for i in board.open_items()}

    def _info(self, spk: str | None, certain: bool) -> dict:
        info = {"certain": certain, "speaker": spk, "echo": self.echo or self.tainted,
                "start": self.start, "cards": dict(self.cards)}
        self.start, self.echo, self.cards, self.start_speaker, self.tainted = None, True, {}, None, False
        return info

    def decide(self, text: str) -> str | None:
        """-> fester Satz | None (kein Befehl: normaler Modell-Turn). Erkennen und Anwenden getrennt (Review
        #981 P1): wirft das Erkennen, Log und normaler Turn, sonst wäre Delta für den ganzen Call stumm; nur wenn das
        Anwenden wirft, steigt der Fehler auf (agent.py sagt dann den festen Satz)."""
        known = self.speakers - {None}
        spk = next(iter(known)) if len(self.speakers) == 1 and known else None
        info = self._info(spk, spk is not None and spk == self.start_speaker)
        if len(self.speakers) > 1:
            logger.info("[delta2] sprach-entscheidung sprecher=mehrere n=%d", len(self.speakers))
        elif None in self.speakers:
            logger.info("[delta2] sprach-entscheidung sprecher=unbekannt")
        self.speakers.clear()
        self.n += 1
        try:   # note_heard mit im try (Review #981): wirft es, normaler Turn statt festem Satz auf jeden Turn
            self.hub.note_heard(self.n, spk)
            is_cmd = self.hub._undo_cmd(text) is not None or self.hub.voice_cmd(text) is not None
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] sprach-erkennung fehler=%s, normaler Turn", type(e).__name__)
            return None
        if not is_cmd:
            return None
        return self.hub.voice(text, spk, info)

    def reset(self) -> None:
        """Delta beginnt zu sprechen: Sprecher-Reste eines verworfenen Turns (Finals ohne on_user_turn_completed)
        nicht in den nächsten Turn tragen (Review #981). Fällt dabei ein Segment eines laufenden Turns weg,
        fehlt der Sprecher und der Hub lehnt ab: fail-closed, nie ein falscher Sprecher."""
        if self.speakers:
            logger.info("[delta2] sprach-entscheidung sprecher-rest verworfen n=%d", len(self.speakers))
        self.speakers.clear()
        self.start, self.echo, self.cards, self.start_speaker = None, True, {}, None



class Board:
    """Ein Objekt je Call. `on_packet` sieht JEDES Datenpaket vor Deltas eigenem Filter (Klicks kommen von
    Menschen) und gibt True zurück, wenn das Paket nur dem Board gehörte."""

    def __init__(self, room: Any, *, is_human: Callable[[Any], bool], is_agent: Callable[[Any], bool],
                 on_fix: Callable[[str, str, dict], None] | None = None) -> None:
        from ..boardcache import BoardCache
        from ..decisions import Hub, chip_label
        from ..opvoice import SenderGate
        from ..participants import human_name

        self.room = room
        self.is_human = is_human
        self.is_agent = is_agent
        self.on_fix = on_fix          # Korrektur (ttl_s, leave) auch in Deltas eigenen Zustand (Zweitreview #966 B3)
        self.gate = SenderGate(room)
        self.cache = BoardCache()
        # Labels wie im bestehenden Worker (Chip des Agenten, Name des Menschen; Zweitreview B5)
        self.hub = Hub(room, is_human=is_human, is_operator=is_agent, human_label=human_name, agent_label=chip_label)
        # wie worker.py: Entscheidungen und Board-Pakete nach Neustart zurück, VOR register(); ein Fehler hier
        # (auch beim Import) kostet nur den Neustart-Zustand, nie den Call-Start (Zweitreview B4)
        # Gesprächsregeln und Fakten der Agenten für Delta (deltanotes, `voicehook-agent delta-rule/delta-note`;
        # Befund Team 12.11.: RPC vh.delta_notes antwortete in Delta 2 mit RpcError). Anders als im alten Worker nur
        # von eigenen Agenten des Kontos: Zeilen von Gästen sind in Delta 2 Daten, nie Anweisungen (#963 F6).
        from ..deltanotes import Hub as NotesHub

        self.notes = NotesHub(room, is_operator=lambda p: is_agent(p) and
                              (getattr(p, "attributes", None) or {}).get("vh.owner_agent") == "1")
        self.savers: dict = {}
        try:
            from ..worker import _restore_call_state

            self.savers = _restore_call_state(room, self.cache, self.hub, self.notes.store)
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] board restore aus: %s", type(e).__name__)
        with contextlib.suppress(Exception):
            self.hub.register()
        with contextlib.suppress(Exception):
            self.notes.register()
        # Sprach-Entscheidungen nur vom signierten Owner (vh.owner=1). Anders als voiceauth.check im alten Worker
        # ohne die Ausnahme „einziger Mensch im Raum“: Delta 2 läuft nur in Konto-Räumen, ein Gast allein (Owner weg
        # oder beim Neuladen) darf nie entscheiden (Zweitreview 2c B1). Fail-closed, falls die Prüfung fehlt.
        self.hub.voice_auth = lambda spk: strict_voice_auth(room, is_human, spk)
        # VoiceTurn belegt jeden Turn (answered_owner_voice, fRogiry6). Schalter aus bis zur Messung im Testcall
        # (AGT-R36, Team 20.11.): VOICEHOOK_OWNER_VOICE=1, sonst bleibt das Feld False.
        self.hub.owner_voice_on = os.environ.get("VOICEHOOK_OWNER_VOICE", "") == "1"
        self.kb = None
        self.kb_store = None
        self.qnet = None   # question_check.Net (Worker setzt es nach dem Session-Start), None = aus
        try:
            self._kanban(room, is_human, is_agent, chip_label)
        except Exception as e:  # noqa: BLE001  ohne Kanban: Konto-Fragen bleiben gesperrt (Hub fail-closed)
            self.kb = None
            logger.warning("[delta2] kanban aus: %s", type(e).__name__)
        room.on("participant_connected", self.on_connected)
        room.on("participant_disconnected", self.on_disconnected)

    def _kanban(self, room: Any, is_human: Callable[[Any], bool], is_agent: Callable[[Any], bool],
                label: Callable[[Any], str]) -> None:
        from .. import kanban_account, kanban_delta, kanban_live

        if not kanban_live.enabled():
            return
        kb = kanban_live.KanbanLive(room, self.hub, account=lambda: kanban_account.account_for_room(room.name),
                                    is_human=is_human, is_operator=is_agent, agent_label=label)
        self.hub.on_kanban_mirror = kb.on_decision
        self.hub.goal_for = kb.goal_for
        self.hub.owner_humans = kb.owners          # Konto-Fragen: nur der Konto-Inhaber klickt (Karte 39)
        self.hub.is_owner_agent = kb.owner_ident
        self.hub.account_for = kb.account
        with contextlib.suppress(Exception):
            kb.register()
        with contextlib.suppress(Exception):
            kb.bind()
        self.kb = kb
        # Antwort auf eine Kanban-Rückfrage (Owner-Klick, auch Leitstern-Vorschlag per propose_goal) ->
        # resolve_pending wie worker.py:2664 (Review #966 F1); die Ansage per Sprache bleibt eine Lücke
        self.kb_store = kanban_delta.load_store() if kanban_delta.enabled() else None
        self.hub.on_kanban = self._on_kanban_answer

    def _on_kanban_answer(self, it: Any, origin: Any) -> None:
        kb, store = self.kb, self.kb_store
        account = kb.account() if kb is not None else None
        fn = getattr(store, "resolve_pending", None)
        if not account or not callable(fn) or not isinstance(origin, dict):
            logger.info("[delta2] kanban antwort nicht aufgelöst grund=%s",
                        "kein_konto" if not account else "kein_store" if not callable(fn) else "keine_herkunft")
        else:
            try:
                res = fn(account, it.id, it.verdict, it.option, origin)
                result = res.get("result", "-") if isinstance(res, dict) else "-"
                sentence = " ".join(str((res or {}).get("sentence") or "").split()) if isinstance(res, dict) else ""
                # nur Kennzahlen, kein Inhalt (Team 11.11.); der Satz wäre die spätere Ansage per Sprache (Lücke)
                logger.info("[delta2] kanban antwort aufgelöst result=%s satz_len=%d", result, len(sentence))
            except Exception as e:  # noqa: BLE001
                logger.warning("[delta2] kanban resolve_pending: %s", getattr(e, "error", None) or type(e).__name__)
        if kb is not None and getattr(it, "click_only", False):   # Leitstern gesetzt/erreicht/verworfen
            with contextlib.suppress(Exception):
                asyncio.create_task(kb.leitsterne())
                if account:
                    asyncio.create_task(kb.push_goals(account))

    # ---- Pakete ----
    def on_packet(self, pkt: Any) -> bool:
        from .. import kanban_live
        from ..decisions import ACK_IDS_MAX, TOPIC_ACK, TOPIC_LEAVE, TOPIC_VOTE

        topic = getattr(pkt, "topic", "") or ""
        p = getattr(pkt, "participant", None)
        if topic == TOPIC_VOTE:   # Klick eines Menschen; vor dem Beitritt gehalten (SenderGate)
            self.gate.dispatch(self.hub.on_vote, pkt)
            return True
        if topic == TOPIC_ACK:
            if p is not None and self.is_agent(p):
                with contextlib.suppress(Exception):
                    obj = json.loads(bytes(pkt.data).decode("utf-8"))
                    if isinstance(obj, dict) and isinstance(obj.get("sender"), str) and isinstance(obj.get("ids"), list):
                        self.hub.on_ack(obj["sender"], obj["ids"][:ACK_IDS_MAX], op=p.identity)
            return True
        if p is None and topic == "operator.card":   # Helfer-Karte vom Server: für neu geladene Browser merken
            with contextlib.suppress(Exception):
                self.cache.note(topic, "server", pkt.data)
            return True
        if p is not None and self.is_agent(p):
            self.cache.back(p.identity)
            if topic == TOPIC_LEAVE:
                self._on_leave(pkt)
                return True
            with contextlib.suppress(Exception):
                fix = self.cache.note(topic, p.identity, pkt.data)
                if fix:
                    asyncio.create_task(self._publish_fixes([fix]))
            with contextlib.suppress(Exception):
                self.hub.on_operator_packet(topic, p.identity)
            if self.kb is not None:
                with contextlib.suppress(Exception):
                    self.kb.on_packet(topic, p, pkt.data)
            if self.qnet is not None:   # versteckte Fragen (question_check.py), wie der alte Worker; nie den Paketweg stören
                with contextlib.suppress(Exception):
                    self.qnet.on_packet(topic, p.identity, pkt.data)
        if self.kb is not None:
            if topic == kanban_live.TOPIC_GOALS_PING:
                with contextlib.suppress(Exception):
                    self.kb.on_goals_ping(p)
                return True
            if topic == kanban_live.TOPIC_GOAL_OP:
                if p is not None and self.is_agent(p):
                    with contextlib.suppress(Exception):
                        self.kb.on_goal_packet(p, pkt.data)
                return True
            if topic == kanban_live.TOPIC_GOALS:
                with contextlib.suppress(Exception):
                    self.kb.on_goals_packet(p, pkt.data)
                return True
        return False

    def _on_leave(self, pkt: Any) -> None:
        who = pkt.participant.identity
        sub = None
        with contextlib.suppress(Exception):
            obj = json.loads(bytes(pkt.data).decode("utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("sub"), str) and obj["sub"].strip():
                sub = " ".join(obj["sub"].split())
        n = self.hub.on_operator_left(who, sub, terminal=True)
        fixes = self.cache.end(who, sub)
        logger.info("[delta2] leave helper=%s boards=%d cards=%d", sub is not None, len(fixes), n)
        if fixes:
            asyncio.create_task(self._publish_fixes(fixes))

    async def _publish_fixes(self, fixes: list) -> None:
        humans = [p.identity for p in (self.room.remote_participants or {}).values() if self.is_human(p)]
        for sender, topic, obj in fixes:
            if self.on_fix is not None:   # wie worker.py:2980: auch Delta kennt den Eintrag nicht mehr
                with contextlib.suppress(Exception):
                    self.on_fix(sender, topic, obj)
            if not humans:
                continue
            with contextlib.suppress(Exception):
                await self.room.local_participant.publish_data(
                    payload=self.cache.correction_payload(sender, obj, topic), topic=topic, reliable=True,
                    destination_identities=humans)

    # ---- Teilnehmer ----
    def on_connected(self, p: Any) -> None:
        self.gate.on_connected(p)
        if self.is_agent(p):
            self.cache.back(p.identity)
            with contextlib.suppress(Exception):
                self.hub.on_operator_connected(p.identity)
        elif self.is_human(p):
            asyncio.create_task(self.cache.replay_to(self.room, p.identity))
            asyncio.create_task(self.hub.replay_to(p.identity))
        if self.kb is not None:
            with contextlib.suppress(Exception):
                self.kb.on_join(p)

    def on_disconnected(self, p: Any) -> None:
        ident = getattr(p, "identity", None)
        self.cache.forget(ident)
        with contextlib.suppress(Exception):
            self.hub.on_operator_left(ident, terminal=False)
        if self.kb is not None:
            with contextlib.suppress(Exception):
                self.kb.on_leave(p)

    # ---- Ende ----
    async def shutdown(self, *, ended: bool) -> None:
        """ended: echtes Call-Ende (kein Mensch mehr im Raum) -> gesicherten Stand löschen, danach nie wieder
        schreiben (wie worker._mark_ended_call). Sonst Neustart (Drain, Deploy, d2-Restart) -> Wartendes schreiben."""
        for sv in self.savers.values():
            with contextlib.suppress(Exception):
                if ended:
                    sv.discard()
                else:
                    await asyncio.to_thread(sv.flush)
        if ended:
            with contextlib.suppress(Exception):
                from ..worker import _mark_room_ended

                _mark_room_ended(str(getattr(self.room, "name", "") or ""), "delta2_end")
        if self.kb is not None:
            with contextlib.suppress(Exception):
                await self.kb.drain()
            with contextlib.suppress(Exception):
                self.kb.close()
