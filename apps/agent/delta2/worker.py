"""Delta 2 Worker (Produktentscheidung 11.11.: „reiß es ab und bau es von scratch“). Eigener Prozess mit eigenem Dispatch-Namen
(VOICEHOOK_DELTA2_AGENT_NAME, Standard voice-ai-d2); der Server gibt ihn nur Räumen der Konten in
VOICEHOOK_DELTA2_ACCOUNTS. Weiterverwendet: Spracherkennung (voice.build_stt), Stimme (voice.build_tts), LLM
(llm.build_llm), Entscheidungs-Board (decisions.Hub) und das CLI-Protokoll (Topics unten, deltaroute.route_payload).
Kein altes Relay, keine Nachfilter, kein Strom-Takt: ein Modellaufruf je Nutzer-Turn.

Protokoll (unverändert für alle Agenten):
  operator.status   {doing, open, done}         -> Board im Lageblock
  operator.activity {lines}                     -> letzte Zeilen im Lageblock
  operator.say      {text, seq}                 -> Delta spricht den Text, operator.say_status an den Absender
  delta.tell        {text, id}                  -> wie say, nur eigene Agenten (vh.owner_agent=1)
  transcript        Nutzer-Finals an alle Agenten (Kontext, weckt nur bei Namensnennung), Delta-Sätze an alle
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from typing import Any

from livekit.agents import (
    AgentServer,
    AgentSession,
    JobContext,
    WorkerOptions,
    cli,
    inference,
    room_io,
)
from livekit.plugins import silero

from ..deltaroute import names_target, route_payload
from . import prompt
from .agent import Delta2
from .state import CallState

logger = logging.getLogger("voicehook.delta2")

AGENT_NAME = os.environ.get("VOICEHOOK_DELTA2_AGENT_NAME", "voice-ai-d2")
EOT_MIN_S = float(os.environ.get("VOICEHOOK_DELTA2_EOT_MIN_S", "0.3"))   # Satzende: kurz, das Modell entscheidet
EOT_MAX_S = float(os.environ.get("VOICEHOOK_DELTA2_EOT_MAX_S", "2.5"))
GREETING = "Hallo, ich bin Delta. Was kann ich für dich tun?"
GREETING_EN = "Hi, I'm Delta. What can I do for you?"
AGENT_KIND = 4   # livekit ParticipantKind.AGENT
KNOWN_TOPICS = ("operator.status", "operator.activity", "operator.say", "delta.tell", "operator.alive", "operator.card",
                "operator.visual")
# Bewusst nicht unterstützt (Abgleich #971 „weg“), aber nie still (Review #971): einmal je Agent und Topic eine
# Nachricht per delta.msg (landet im Chat des Agenten, CLI 0.35.6), jedes Paket gezählt im Log.
UNSUPPORTED = {
    "operator.persona": ("Delta 2 nimmt keinen Prompt von Agenten an (operator.persona). Regeln für Delta: "
                         "voicehook-agent delta-rule \"…\" (nur mit Agenten-Schlüssel)."),
    "operator.inject": ("Delta 2 nimmt keinen Text in seinen Verlauf an (operator.inject). Sag es über "
                        "voicehook-agent say, Board oder Aktivität."),
    "operator.mode": ("Delta 2 kennt nur den Normalmodus (operator.mode). Live- und Power-Modus schaltet der Raum "
                      "über die Seite, dann übernimmt der passende Worker."),
}


def _attrs(p: Any) -> dict:
    return dict(getattr(p, "attributes", None) or {})


def is_agent(p: Any) -> bool:
    """CLI-/Bridge-Agent (vh.role=agent). Der Worker selbst ist kind 4 und nie Teilnehmer im Zustand."""
    return _attrs(p).get("vh.role") == "agent"


def is_human(p: Any) -> bool:
    try:
        kind = int(getattr(p, "kind", 0))
    except (TypeError, ValueError):
        kind = 0
    ident = str(getattr(p, "identity", "") or "")
    return kind != AGENT_KIND and not is_agent(p) and not ident.startswith(("agent-", "voice-ai"))


def _label(p: Any) -> str:
    a = _attrs(p)
    return a.get("vh.name") or getattr(p, "name", "") or getattr(p, "identity", "")


def pick_agent(st: CallState, to: str):  # noqa: ANN201
    """Ziel einer Weitergabe: nur eigene Agenten des Kontos (signiertes vh.owner_agent=1, Karte 39 / Review #963),
    Gäste nie; Treffer über vollen Namen, Vornamen oder Namensteil. -> Agent | None."""
    return st.find_agent(to, owner=True)


D2_RUNDIR = os.environ.get("VOICEHOOK_D2_RUNDIR", "/run/voicehook-d2/rooms")


def _room_marker(room: str, on: bool) -> None:
    """Datei je laufendem Raum (nur der Name, kein Inhalt); fehlt das Verzeichnis (lokal), passiert nichts."""
    import re

    safe = re.sub(r"[^A-Za-z0-9._-]", "_", room or "")[:120]
    if not safe:
        return
    path = os.path.join(D2_RUNDIR, safe)
    with contextlib.suppress(OSError):
        if on:
            os.makedirs(D2_RUNDIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(str(int(time.time())))
        else:
            os.remove(path)


def route_plan(st: CallState, to: str, question: str):  # noqa: ANN201
    """Weitergabe planen (rein, testbar): -> None (kein eigenes Ziel) | (Agent, None) schon geweckt |
    (Agent, Paket). speaker_owner nur mit signiertem vh.owner des letzten Nutzer-Satzes und nie, sobald ein
    Gast-Agent im Raum ist (Review #963 F6)."""
    hit = pick_agent(st, to)
    if hit is None:
        return None
    if hit.identity in st.last_woken:
        return hit, None
    payload = route_payload(op=hit.identity, label=hit.name, question=question, why=None, part=[],
                            helper=None, en=False)
    payload["speaker_owner"] = st.last_user_owner is True and not any(not a.owner_agent for a in st.agents.values())
    return hit, payload


def user_turn_msg(st: CallState, text: str, *, speaker: str, owner: bool) -> dict:
    """Finaler Nutzer-Satz an alle Agenten. Nennt er einen Agenten beim Namen, trägt das Paket addressed_by "name":
    ein Join mit --data-channel wacht nur damit (oder mit routed_by_delta) auf (CLI relay.wakes_data_channel).
    Befund 12.11. keen-solid-onyx-EBT5: ohne addressed_by weckte „Timo, …“ Timo nie, und Delta leitete den Satz
    als „schon geweckt“ auch nicht weiter."""
    hits = [a for a in st.agents.values() if names_target(text, a.name)]
    named = [a.identity for a in hits]
    msg = {"id": "d2u-" + secrets.token_hex(6), "role": "user", "final": True, "text": text, "ts": time.time(),
           "speaker": speaker, "speaker_owner": owner,
           "addressed_ids": named, "wake": {"scope": "agents" if named else "none", "ids": named, "helper": ""}}
    if named:
        msg.update({"addressed_by": "name", "addressed_to": [a.name for a in hits]})
    return msg


TOPIC_SESSIONS = "delta.sessions"   # == participants.TOPIC_SESSIONS (Server -> Worker {sessions: [{name, topic}]})


def on_sessions(st: CallState, p: Any, raw: bytes) -> bool:
    """Sessions im Call (watch_sessions.publish_in_call per SendData): nur ohne Teilnehmer (Server), nie von
    Teilnehmern; abgelehnt und Unsinn gezählt (st.dropped). -> angenommen?"""
    if p is not None:
        st.dropped["delta.sessions:teilnehmer"] = st.dropped.get("delta.sessions:teilnehmer", 0) + 1
        logger.info("[delta2] delta.sessions abgelehnt grund=nicht_vom_server n=%d",
                    st.dropped["delta.sessions:teilnehmer"])
        return False
    try:
        obj = json.loads(bytes(raw).decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        obj = None
    if st.set_sessions(obj.get("sessions") if isinstance(obj, dict) else None):
        logger.info("[delta2] sessions im call n=%d", st.sessions_total)
    return isinstance(obj, dict) and isinstance(obj.get("sessions"), list)


def visual_packet(st: CallState, sender: str, data: dict, limiter: Any, now_turn: Callable[[str], str]) -> dict | None:
    """operator.visual {shape, emotion?} eines Agenten -> vh.visual-Paket (Vertrag v1) oder None. Ungültiges und
    mehr als eine Form je 2 s und Agent (visual.ShapeLimiter, wie relay.on_op_visual) gezählt und geloggt, nie still."""
    from ..visual import normalize_emotion, normalize_shape, visual_payload

    emo, shape = normalize_emotion(data.get("emotion")), normalize_shape(data.get("shape"))
    if shape is not None and not limiter.allow(sender):
        st.dropped["operator.visual:rate"] = st.dropped.get("operator.visual:rate", 0) + 1
        logger.info("[delta2] form verworfen grund=rate n=%d", st.dropped["operator.visual:rate"])
        shape = None
    if emo is None and shape is None:
        st.dropped["operator.visual:leer"] = st.dropped.get("operator.visual:leer", 0) + 1
        logger.info("[delta2] visual verworfen grund=ungueltig_oder_leer n=%d", st.dropped["operator.visual:leer"])
        return None
    return visual_payload(now_turn("o"), sender, emo, shape)


def audio_stats(room_name: str, p: Any, raw: bytes) -> bool:
    """client.audio.stats (clientaudio.py): Wiedergabe-Zahlen aus dem Browser eines Menschen als eine Logzeile, wie im
    alten Worker. Nur Menschen, nur Kennzahlen, nie Inhalte. -> True, wenn geloggt."""
    from .. import clientaudio

    if p is None or not is_human(p):
        return False
    stats = clientaudio.parse(raw)
    if stats is None:
        return False
    logger.info(clientaudio.log_line(room_name, p.identity, stats))
    return True


def make_quota_drop(open_says: dict, quota_dropped: set, publish: Callable[..., Any],
                    session_ref: Callable[[], Any]) -> Callable[[str], int]:
    """CallGuard on_quota (Gratis-Topf bzw. Guthaben aus, wie relay.quota_drop): Delta verstummt sofort, damit die
    Ansage „Guthaben aufgebraucht“ sicher kommt; jede offene Agenten-Ansage endet als dropped, reason quota,
    spoken false, statt ungebucht weiterzulaufen oder stumm zu verschwinden (Zweitreview 3b Befund 1)."""
    def _drop(why: str) -> int:
        n = 0
        for key, (h, seq, sender, tp) in list(open_says.items()):
            quota_dropped.add(key)
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
            asyncio.create_task(publish(tp, {"seq": seq, "id": seq, "state": "dropped", "reason": "quota",
                                             "spoken": False, "quota": why}, [sender]))
            n += 1
        open_says.clear()
        with contextlib.suppress(Exception):
            session_ref().interrupt(force=True)   # eigene Antwort oder Takt-Ansage
        logger.warning("[delta2] guthaben aus grund=%s ansagen_verworfen=%d", why, n)
        return n

    return _drop


def mark_ended_fn(board: Any, call_end: dict, mark_room: Callable[[str, str], None]) -> Callable[[str, str], None]:
    """mark_ended des CallGuard: echtes Call-Ende. Merkt es für den Shutdown, verwirft den gesicherten Stand (danach
    schreibt kein Saver mehr, wie worker._mark_ended_call) und markiert den Raum als beendet (Server: 410)."""
    def _mark(name: str, reason: str) -> None:
        call_end["ended"] = True
        for sv in board.savers.values():
            with contextlib.suppress(Exception):
                sv.discard()
        mark_room(name, reason)

    return _mark


def allowed_room(room: str) -> bool:
    """Gleiche Regel wie server._delta2_for (delta2.gate, fail-closed)."""
    from .gate import room_allowed

    return room_allowed(room)


def other_voice_worker(room: Any, ctx: Any) -> bool:
    """Ist schon ein anderer Sprach-Worker (kind 4, nicht ich) im Raum? Dann nie dazu (Review #963 F1)."""
    me = getattr(getattr(room, "local_participant", None), "identity", None)
    for p in (getattr(room, "remote_participants", None) or {}).values():
        try:
            kind = int(getattr(p, "kind", 0))
        except (TypeError, ValueError):
            kind = 0
        if kind == AGENT_KIND and getattr(p, "identity", None) != me:
            return True
    return False


def _prewarm(proc: Any) -> None:
    proc.userdata["vad"] = silero.VAD.load()


async def entrypoint(ctx: JobContext) -> None:  # noqa: C901 - ein Ablauf, bewusst an einer Stelle
    from .. import lang as call_lang
    from .. import llm as llm_mod
    from .. import voice
    from .board import Board, VoiceTurn
    from .langvoice import TOPIC_LANG, TOPIC_VOICE, LangVoice
    from .takt import TOPIC_TAKT, Takt

    await ctx.connect()
    room = ctx.room
    from .. import probe_room  # noqa: PLC0415

    if probe_room.is_probe_room(room.name):   # Annahme-Probe des Deploys: beigetreten, gehen, nichts sonst
        await probe_room.serve(ctx)
        return
    if not allowed_room(room.name) or other_voice_worker(room, ctx):
        # Abrechnung (Review #963): Delta 2 rechnet nichts ab, darum NUR Räume freigeschalteter Konten. Ein falsch
        # dispatchter Raum wird sofort verlassen, sichtbar im Log (nie still bedient).
        logger.warning("[delta2] raum nicht freigeschaltet oder schon ein Sprach-Worker da, verlasse room=%s", room.name)
        ctx.shutdown(reason="delta2_not_allowed_or_duplicate_voice_agent")
        return
    st = CallState()
    # Call-Sprache aus den Raum-Metadaten (vh.lang), vor STT, Stimme und Kern; vorher sprach Delta 2 immer Deutsch
    call_lang.set_current(call_lang.from_room_metadata(getattr(room, "metadata", "") or ""))
    # Verlauf für eigene Agenten (`voicehook-agent transcript`, operator.transcript_request) wie im alten Worker;
    # Befund Team 12.11. keen-solid-onyx-EBT5: Delta 2 antwortete nie, die CLI lief in den Timeout
    from .. import calltranscript as calltx

    call_tx = calltx.CallTranscript()
    lp = room.local_participant
    _room_marker(room.name, True)   # voicehook-release d2_sync: kein Neustart bei laufenden Räumen

    async def _unmark() -> None:   # sofort registriert: auch bei einem Fehler weiter unten bleibt kein Marker stehen
        _room_marker(room.name, False)

    ctx.add_shutdown_callback(_unmark)

    async def publish(topic: str, payload: dict, to: list[str] | None = None) -> bool:
        try:
            await lp.publish_data(payload=json.dumps(payload, ensure_ascii=False).encode(), topic=topic,
                                  reliable=True, **({"destination_identities": to} if to else {}))
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] senden %s fehlgeschlagen: %s", topic, type(e).__name__)
            return False

    # Abrechnung (billing.py, Block 3b): Zulassung VOR jeder Session, wie im alten Worker (fail-closed)
    from .billing import Billing

    billing = Billing(ctx, publish=publish)
    refused = await asyncio.to_thread(billing.admit)
    if refused:
        logger.warning("[delta2] abrechnung lehnt ab grund=%s room=%s", refused, room.name)
        ctx.shutdown(reason=refused)
        return
    ctx.add_shutdown_callback(billing.on_shutdown)

    def track(p: Any) -> None:
        if is_agent(p):
            st.join(p.identity, _attrs(p), is_agent=True, name=_label(p))
        elif is_human(p):
            st.join(p.identity, _attrs(p), is_agent=False, name=_label(p))

    for p in room.remote_participants.values():
        track(p)
    room.on("participant_connected", track)
    room.on("participant_attributes_changed", lambda _ch, p: track(p))
    room.on("participant_disconnected", lambda p: st.leave(p.identity))

    # Sprache und Stimme im Call (langvoice.py): nur Menschen schalten, Stand über Raum-Metadaten und Attribute
    async def _write_meta(meta: str) -> None:
        from livekit import api as lk_api

        await ctx.api.room.update_room_metadata(lk_api.UpdateRoomMetadataRequest(room=room.name, metadata=meta))

    async def _persist(p: Any, attrs: dict) -> None:
        try:
            from livekit import api as lk_api

            await ctx.api.room.update_participant(lk_api.UpdateParticipantRequest(
                room=room.name, identity=p.identity, attributes=attrs))
        except Exception as e:  # noqa: BLE001  ohne Server-API: wenigstens dieser Worker weiß es
            logger.warning("[delta2] stimme attribut fehler=%s", type(e).__name__)
            with contextlib.suppress(Exception):
                p.attributes.update(attrs)

    langvoice = LangVoice(room, publish=publish, write_meta=_write_meta, persist=_persist, is_human=is_human)
    takt = Takt(room, publish=publish, is_human=is_human)   # Regler „Delta gibt Statusupdates“ (takt.py)
    room.on("participant_disconnected", lambda p: takt.forget(p.identity))
    room.on("room_metadata_changed", langvoice.switch.on_metadata)
    langvoice.sync_voice()   # vor build_tts: die gemerkte Wahl gilt schon für den Gruß
    for ev in ("participant_connected", "participant_attributes_changed"):
        room.on(ev, lambda *_a: langvoice.sync_voice())

    # Mikro/Ton aus, weg (humanstate.py, Abgleich #971 delta.human): die Seite meldet ihren Zustand, der Worker setzt
    # ihn als Attribute am Menschen (Browser dürfen keine eigenen Attribute setzen); alle lesen sie (Chip, CLI
    # human_state, follow_live_input). Hört niemand zu, beginnt Delta keine Ansage; zurück: ein Satz, was kam.
    from ..humanstate import ATTR_AWAY, ATTR_MIC, ATTR_SPEAKER, TOPIC_HUMAN, state_of

    card_queue: list[dict] = []   # neue Karten, angesagt nur in einer echten Pause (wie relay.on_card)

    async def _on_human_packet(p: Any, raw: bytes) -> None:
        try:
            data = json.loads(bytes(raw).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return
        if not isinstance(data, dict):
            return
        attrs = {a: "1" if data.get(k) is True else "0"
                 for k, a in (("mic_muted", ATTR_MIC), ("speaker_muted", ATTR_SPEAKER), ("away", ATTR_AWAY))
                 if isinstance(data.get(k), bool)}
        cur = _attrs(p)
        if not attrs or all(cur.get(a) == v for a, v in attrs.items()):
            return
        logger.info("[delta2] human-state %s", " ".join(f"{a.split('.')[-1]}={v}" for a, v in sorted(attrs.items())))
        try:
            from livekit import api as lk_api

            await ctx.api.room.update_participant(lk_api.UpdateParticipantRequest(
                room=room.name, identity=p.identity, attributes=attrs))
        except Exception as e:  # noqa: BLE001
            logger.warning("[delta2] human-state setzen fehlgeschlagen: %s", type(e).__name__)

    def _human_state(*_a: Any) -> None:
        hs = [q for q in (room.remote_participants or {}).values() if is_human(q)]
        back = st.set_human_state(state_of(hs))
        if back:
            # ein Satz: Rück-Satz plus wartende Kartenansagen zusammen (Review #984), nicht zwei hintereinander
            cards = [c for c in card_queue if st.still_shown(c)]
            card_queue.clear()
            line = " ".join(x for x in (prompt.return_line(back, en=call_lang.is_en()), prompt.card_line(cards, en=call_lang.is_en())) if x)
            logger.info("[delta2] zurück, verpasste ansagen n=%d karten=%d", len(back), len(cards))
            with contextlib.suppress(Exception):
                session.say(line, add_to_chat_ctx=False)

    for ev in ("participant_connected", "participant_disconnected", "participant_attributes_changed"):
        room.on(ev, _human_state)

    # Entscheidungs-Board, Board-Cache, Neustart-Zustand, Konto-Kanban wie im bestehenden Worker (board.py;
    # Befund Produktentscheidung 12.11.: Klicks wurden nicht abgeräumt, weil der Hub keine Pakete bekam)
    def board_fix(sender: str, topic: str, obj: dict) -> None:
        """Korrektur des Board-Cache (ttl_s abgelaufen, operator.leave): auch Deltas Lageblock vergisst den Eintrag."""
        if topic == "operator.status":
            st.board(sender, obj if isinstance(obj, dict) else {}, reply=False)   # Korrektur, keine Antwort
        elif topic == "operator.activity" and sender in st.agents:
            st.agents[sender].activity.clear()

    board = Board(room, is_human=is_human, is_agent=is_agent, on_fix=board_fix)
    dec_hub = board.hub
    st.notes = board.notes.store   # delta-rule/delta-note eigener Agenten in den Lageblock
    # Zuständigkeits-Roster des Kontos (roster.py, Karte XXXXXXXX): auch wer fehlt, steht im Lageblock
    from .roster import Roster

    roster = Roster(room)
    await asyncio.to_thread(roster.load)
    st.roster = roster
    for p in list(room.remote_participants.values()):
        roster.on_join(p)
    room.on("participant_connected", roster.on_join)


    def _announce_card() -> None:
        if not card_queue or st.silent() or getattr(session, "user_state", "") == "speaking" or getattr(
                session, "agent_state", "") not in ("listening", "idle"):
            return
        cards = [c for c in card_queue if st.still_shown(c)]   # inzwischen entfernte nicht mehr ansagen
        card_queue.clear()
        line = prompt.card_line(cards, en=call_lang.is_en())
        if line:
            with contextlib.suppress(Exception):
                session.say(line, add_to_chat_ctx=False)

    async def decide_tick() -> None:
        while True:
            await asyncio.sleep(1.0)
            with contextlib.suppress(Exception):
                _announce_card()
            with contextlib.suppress(Exception):
                takt.tick()   # Statusupdate in einer echten Pause (statustakt.POLL_S = 1 s)
            if board.qnet is not None:
                with contextlib.suppress(Exception):
                    board.qnet.tick()   # Fragen-Check: fällige Rückfragen an Agenten
            with contextlib.suppress(Exception):
                dec_hub.tick()
                # Kanban-Fragen (audience owner) nur, solange kein Gast-Mensch zuhört: das Modell spricht zu allen
                # (Zweitreview 2c, Nebenbefund; der Hub verschweigt sie Gästen ebenso)
                guest_ear = any(is_human(q) and _attrs(q).get("vh.owner") != "1"
                                for q in (room.remote_participants or {}).values())
                items = dec_hub.board.open_items()
                hidden = [i for i in items if guest_ear and getattr(i, "audience", None) == "owner"]
                st.cards_hidden = len(hidden)   # sichtbar gezählt im Lageblock, nie still
                st.cards = [{"n": i.number, "question": i.question, "who": i.agent or i.op, "state": i.state}
                            for i in items if i not in hidden]

    tick_task = asyncio.create_task(decide_tick())
    # Buchhaltung je Agent (books.py, SS2kwgDK): offene Lücken als vollständiger Stand nur an den Agenten
    from .books import Books

    books = Books(room, publish=publish, is_agent=is_agent, hub=dec_hub, qnet=lambda: board.qnet)
    books.start()
    room.on("participant_connected", books.on_connected)
    call_end = {"ended": False}   # setzt der CallGuard (mark_ended), nie „kein Mensch beim Shutdown“

    async def _shutdown() -> None:
        tick_task.cancel()
        books.stop()
        call_tx.clear()   # Verlauf nur so lange wie der Worker im Call ist
        # echtes Ende markiert NUR der CallGuard (mark_ended: Leerlauf-Frist abgelaufen, Höchstdauer, Raum gelöscht);
        # jeder andere Shutdown (Drain, Deploy, d2-Neustart, auch mitten in einem Browser-Reconnect ohne Menschen im
        # Raum) schreibt das Wartende (Karte XXXXXXXX: vorher war das Board nach so einem Neustart weg)
        ended = call_end["ended"]
        await board.shutdown(ended=ended)

    # früh, vor session.start: auch ein Drain während Start oder Gruß schreibt den Stand (Zweitreview #966 B2)
    ctx.add_shutdown_callback(_shutdown)

    async def route(to: str, question: str):  # noqa: ANN202
        """Frage an den Agenten, dessen Name `to` trifft (Vorname reicht). -> Agent | None (der Empfänger selbst,
        damit der Lebenszeichen-Check dieselbe Session prüft wie die Weitergabe, Review #978)."""
        plan = route_plan(st, to, question)
        if plan is None:
            return None
        hit, payload = plan
        if payload is None:   # „ein Agent, mach X“: ein Agent hat den Satz schon (Wecken), nicht doppelt (#963 F7)
            logger.info("[delta2] route schon geweckt, nicht doppelt gesendet")
            st.handoff(hit.identity, hit.name, question)
            return hit
        ok = await publish("transcript", payload, [hit.identity])
        logger.info("[delta2] route an=%s ok=%s q_len=%d", "agent", ok, len(question or ""))
        if ok:   # offen bis zur Rückmeldung des Agenten (Lageblock „Offene Weitergaben“)
            st.handoff(hit.identity, hit.name, question)
            books.on_routed(hit.identity, payload)
        return hit if ok else None

    voice_turn = VoiceTurn(dec_hub)   # Sprecher je Segment, note_heard je Turn (Zweitreview 2c B2/B3)
    def _voice_cmd(text: str) -> bool:
        """Feste Sprachbefehle im Code, kein Modellaufruf: Sprache („sprich Englisch“), Takt („Updates aus“)."""
        return langvoice.voice_command(text) or takt.voice_command(text)

    agent = Delta2(st, route, en=call_lang.is_en(), decide_voice=voice_turn.decide, lang_voice=_voice_cmd)
    session = AgentSession(
        stt=voice.build_stt(), tts=voice.build_tts(), llm=llm_mod.build_llm(),
        vad=ctx.proc.userdata.get("vad") or silero.VAD.load(),
        turn_handling={"preemptive_generation": {"enabled": False},   # genau ein Modellaufruf je Turn (#963 F3)
                       "turn_detection": inference.TurnDetector(),
                       "endpointing": {"mode": "fixed", "min_delay": EOT_MIN_S, "max_delay": EOT_MAX_S}},
    )
    langvoice.attach(session, agent)
    session.on("metrics_collected", billing.on_metrics)   # jedes Kostenereignis: Gratis-Topf, dann Guthaben

    # Laufende und eingereihte Agenten-Ansagen (operator.say/delta.tell): bei Guthaben 0 sichtbar verworfen (quota_drop)
    open_says: dict[int, tuple] = {}
    quota_dropped: set[int] = set()

    quota_drop = make_quota_drop(open_says, quota_dropped, publish, lambda: session)

    # CallGuard wie im alten Worker (Block 3a, Karte XXXXXXXX): Leerlauf ohne Menschen (Reconnect-Frist, länger bei
    # wartenden Agenten nach unerwartetem Abbruch), optionale Höchstdauer (Admin), Ende mit call_end an alle, Raum
    # löschen und als beendet merken. Vor session.start scharf: auch ein hängender Start ist begrenzt.
    from ..worker import (
        CallGuard,
        _mark_room_ended,
        idle_no_human_agent_seconds,
        idle_no_human_seconds,
        max_call_seconds,
    )

    _mark_ended = mark_ended_fn(board, call_end, _mark_room_ended)
    guard = CallGuard(ctx, session, max_seconds=max_call_seconds(), idle_seconds=idle_no_human_seconds(),
                      agent_idle_seconds=idle_no_human_agent_seconds(), mark_ended=_mark_ended,
                      on_end=billing.on_end, on_quota=quota_drop)
    guard.start()
    billing.start(guard, session, is_human=is_human)   # Ledger ab Sekunde 0, Gratis-Stand, Vorwarnung
    takt.attach(session, st)
    # Sicherheitsnetz gegen versteckte Fragen (question_check.py, Produktentscheidung 20.10.), unverändert aus dem alten Worker:
    # Fragen im Board/Feed eines Agenten -> Rückfrage an DIESEN Agenten (operator.question_check), nie eine Karte,
    # nie im Sprechpfad; RPC vh.question_check für die Bestätigung „keine Frage“. Aus ohne Schlüssel/VOICEHOOK_QCHECK.
    from ..worker import _build_qnet

    board.qnet = _build_qnet(room, dec_hub, session, False)

    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        takt.user_state(str(getattr(ev, "new_state", "") or ""))
        if getattr(ev, "new_state", None) == "speaking":
            lp = getattr(getattr(session, "_room_io", None), "linked_participant", None)
            voice_turn.user_started(getattr(lp, "identity", None))   # Echo, Karten, Sprecher beim Beginn (fRogiry6)

    # ---- Transkripte: Nutzer-Finals an alle Agenten (Kontext), Delta-Sätze an alle ----
    @session.on("user_input_transcribed")
    def _on_user(ev: Any) -> None:
        if not getattr(ev, "is_final", False):
            return
        text = str(getattr(ev, "transcript", "") or "").strip()
        if not text:
            return
        p = getattr(getattr(session, "_room_io", None), "linked_participant", None)
        voice_turn.heard(getattr(p, "identity", None))
        takt.user_turn()
        owner = p is not None and _attrs(p).get("vh.owner") == "1"
        st.last_user_owner = owner
        msg = user_turn_msg(st, text, speaker=_label(p) if p is not None else "", owner=owner)
        st.last_woken |= set(msg["addressed_ids"])   # je Turn gesammelt (mehrere STT-Segmente), Reset nach Antwort
        call_tx.note(msg)
        asyncio.create_task(publish("transcript", msg))

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        if getattr(ev, "new_state", None) == "speaking":
            voice_turn.reset()
        voice_turn.agent_state(str(getattr(ev, "new_state", "") or ""))

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        item = getattr(ev, "item", None)
        if getattr(item, "role", None) == "assistant":
            st.last_woken = set()   # Turn beantwortet: das nächste Wecken gilt neu
            takt.replied()
        if getattr(item, "role", None) == "assistant" and getattr(item, "text_content", None):
            line = {"id": "d2a-" + secrets.token_hex(6), "role": "agent", "final": True, "speaker": "Delta",
                    "text": item.text_content, "ts": time.time()}
            if getattr(item, "interrupted", False):
                line["interrupted"] = True
            call_tx.note(line)
            asyncio.create_task(publish("transcript", line))

    # ---- Pakete der Agenten ----
    unsupported_told: set[tuple[str, str]] = set()
    from ..visual import TOPIC_VISUAL, ShapeLimiter, new_turn_id

    shapes_rate = ShapeLimiter()   # 1 Form je 2 s und Agent (Produktentscheidung 06.10.)

    def on_data(pkt: Any) -> None:
        # zuerst das Board: Klicks (delta.decide) kommen von Menschen, Quittungen/leave/Board-Pakete von Agenten
        with contextlib.suppress(Exception):
            if board.on_packet(pkt):
                return
        topic = getattr(pkt, "topic", "") or ""
        p = getattr(pkt, "participant", None)
        sender = getattr(p, "identity", None)
        if topic == TOPIC_SESSIONS:   # Sessions im Call: nur vom Server selbst (kein Teilnehmer), wie der alte Worker
            on_sessions(st, p, pkt.data)
            return
        if topic == "client.audio.stats":   # Wiedergabe-Zahlen des Browsers, eine Logzeile, nur Kennzahlen
            with contextlib.suppress(Exception):   # Telemetrie stört nie den Call
                audio_stats(room.name, p, pkt.data)
            return
        if topic == TOPIC_TAKT:   # Regler „Delta gibt Statusupdates“, nur Menschen (takt prüft)
            asyncio.create_task(takt.on_packet(pkt))
            return
        if billing.on_packet(pkt):   # vh.payer: Zahler wechselt im Call (nur Menschen, Bindung aus der DB)
            return
        if topic == TOPIC_LANG:   # Umschalter der Seite, nur Menschen (langvoice prüft)
            asyncio.create_task(langvoice.on_lang_packet(pkt))
            return
        if topic == TOPIC_VOICE:  # Stimmwahl der Seite, nur Menschen
            langvoice.on_voice_packet(pkt)
            return
        if topic == TOPIC_HUMAN:   # nur vom Menschen selbst, nie von Agenten
            if p is not None and is_human(p):
                asyncio.create_task(_on_human_packet(p, pkt.data))
            return
        if not sender or sender not in st.agents:
            return
        if topic in UNSUPPORTED:
            n = st.dropped.get(topic, 0) + 1
            st.dropped[topic] = n
            logger.info("[delta2] nicht unterstützt topic=%s n=%d", topic, n)
            if (sender, topic) not in unsupported_told:
                unsupported_told.add((sender, topic))
                asyncio.create_task(publish("delta.msg", {"id": "d2-unsup-" + secrets.token_hex(4), "to": [sender],
                                                          "text": UNSUPPORTED[topic]}, [sender]))
            return
        if topic == "operator.interrupt":   # eigener Agent stoppt Deltas laufenden Satz (Abgleich #971)
            if st.agents[sender].owner_agent:
                if not st.interrupt_ok():
                    logger.info("[delta2] unterbrechen gedrosselt n=%d", st.dropped["operator.interrupt:gedrosselt"])
                    return
                with contextlib.suppress(Exception):
                    session.interrupt()
                logger.info("[delta2] unterbrochen von eigenem Agenten")
            else:
                logger.info("[delta2] unterbrechen abgelehnt grund=not_owner_agent")
                if (sender, topic) not in unsupported_told:
                    unsupported_told.add((sender, topic))
                    asyncio.create_task(publish("delta.msg", {
                        "id": "d2-unsup-" + secrets.token_hex(4), "to": [sender],
                        "text": "Delta unterbrechen dürfen nur eigene Agenten des Kontos (mit Agenten-Schlüssel)."}, [sender]))
            return
        if topic == calltx.TOPIC_REQUEST:   # Verlauf nur an eigene Agenten, Antwort nur an den Fragenden
            asyncio.create_task(calltx.on_request(call_tx, room.local_participant.publish_data, p, pkt.data,
                                                  lambda q: is_agent(q) and _attrs(q).get("vh.owner_agent") == "1"))
            return
        if topic not in KNOWN_TOPICS:
            return   # alive, Seite usw.: kein Delta-Thema (Board-Pakete hat board.on_packet schon gesehen)
        try:
            data = json.loads(bytes(pkt.data).decode("utf-8"))
        except Exception:  # noqa: BLE001
            data = None
        if not isinstance(data, dict):
            st.dropped["bad_json"] = st.dropped.get("bad_json", 0) + 1
            logger.info("[delta2] paket verworfen grund=bad_json topic=%s n=%d", topic, st.dropped["bad_json"])
            return
        if topic == "operator.visual":   # Form/Emotion auf der Seite, ohne Sprache (vh.visual an alle)
            vis = visual_packet(st, sender, data, shapes_rate, new_turn_id)
            if vis is not None:
                asyncio.create_task(publish(TOPIC_VISUAL, vis))
            return
        if topic == "operator.alive":
            st.alive_packet(sender, data)
            return
        if topic == "operator.card":   # neue Karte: einmal kurz ansagen, in der nächsten Pause (decide_tick)
            card = st.card_shown(sender, data)
            if card is not None:
                card_queue.append(card)
            return
        if topic == "operator.status":
            st.board(sender, data)
            takt.on_board(sender, data)   # nur eigene Agenten lösen Statusupdates aus
            books.on_board(sender, data)
        elif topic == "operator.activity":
            st.activity(sender, data)
            takt.on_activity(sender, data)
        elif topic in ("operator.say", "delta.tell"):
            if topic == "delta.tell" and not st.agents[sender].owner_agent:
                asyncio.create_task(publish("delta.tell_status", {"id": data.get("id"), "state": "rejected",
                                                                  "reason": "not_owner_agent"}, [sender]))
                logger.info("[delta2] tell abgelehnt grund=not_owner_agent")
                return
            text = str(data.get("text") or "").strip()
            if not text:
                return
            st.agent_said(sender, text)
            takt.on_said(text)
            books.on_answered(sender)   # Buchhaltung: an ihn geroutete Fragen beantwortet
            call_tx.note({"id": "d2o-" + secrets.token_hex(6), "role": "operator", "final": True,
                          "speaker": st.name_of(sender), "text": text})
            seq = data.get("seq") if topic == "operator.say" else data.get("id")
            status_topic = "operator.say_status" if topic == "operator.say" else "delta.tell_status"
            if st.silent():
                # niemand hört zu: nicht sprechen, sichtbar verworfen (reason muted wie relay.MUTED); die Ansage
                # steht im Lageblock, beim Zurückkommen sagt Delta einen Satz, wie viele von wem kamen
                st.missed.append(st.name_of(sender))
                logger.info("[delta2] ansage nicht gesprochen grund=muted n=%d", len(st.missed))
                asyncio.create_task(publish(status_topic, {"seq": seq, "id": seq, "state": "dropped",
                                                           "reason": "muted"}, [sender]))
                return
            if topic == "delta.tell" and data.get("verbatim") is not True:
                # tell ohne --wörtlich: Delta sagt es in eigenen Worten (CLI telldelta: verbatim false); nur eigene
                # Agenten kommen hierher. --vorrang: Delta 2 hat keine Warteschlange vor tell, es kommt sofort dran.
                handle = session.generate_reply(instructions=(
                    f"Dein eigener Agent {st.name_of(sender)} bittet dich, der Person im Call Folgendes zu sagen. "
                    f"Sag es in einem kurzen, natürlichen Satz in deinen Worten, ohne etwas hinzuzufügen: {text}"))
            else:
                # nie als Delta-Satz in den Verlauf (Gast-Injektion, #963 F6); der Lageblock führt die Ansage als Daten
                handle = session.say(text, add_to_chat_ctx=False)
            asyncio.create_task(publish(status_topic, {"seq": seq, "id": seq, "state": "queued"}, [sender]))
            open_says[id(handle)] = (handle, seq, sender, status_topic)

            def _done(h: Any, s: Any = seq, who: str = sender, tp: str = status_topic) -> None:
                open_says.pop(id(h), None)
                if id(h) in quota_dropped:   # schon als dropped/quota gemeldet (quota_drop)
                    return
                state = "interrupted" if getattr(h, "interrupted", False) else "spoken"   # #963 F8
                asyncio.create_task(publish(tp, {"seq": s, "id": s, "state": state}, [who]))

            with contextlib.suppress(Exception):
                handle.add_done_callback(_done)

    room.on("data_received", on_data)

    # Kein Text-Eingang (lk.chat): die Seite sendet keinen Chat, und ein getippter Satz liefe an der Sprach-
    # Entscheidung vorbei direkt ins Modell (Review #981). Delta 2 hört nur Sprache.
    # close_on_disconnect=False wie im alten Worker (ROOM_OPTIONS_KW, Vorfall 06.10.): sonst schloss ein Reload oder
    # Reconnect des verknüpften Menschen die Session, Delta 2 blieb stumm im Raum. Das Ende gehört allein dem CallGuard.
    from ..worker import ROOM_OPTIONS_KW, relink_room_io

    await session.start(agent=agent, room=room,
                        room_options=room_io.RoomOptions(text_input=False, **ROOM_OPTIONS_KW))
    room.on("participant_connected", lambda p: relink_room_io(session, room, p))   # Rückkehr, auch neue Identität
    room.on("track_published", lambda _pub, p: relink_room_io(session, room, p))   # Mikro kommt später
    # Eingang folgt dem Mikro, das Ton liefert (Browser stumm -> Telefon, Telefon aufgelegt -> Browser), wie im alten
    # Worker (worker.follow_live_input); Abgleich #971: Delta 2 hing sonst am zuerst verknüpften Menschen fest
    from ..worker import follow_live_input

    def _follow_input(*_a: Any) -> None:
        with contextlib.suppress(Exception):
            follow_live_input(session, room)

    for ev in ("participant_connected", "participant_disconnected", "track_published", "track_unpublished",
               "track_muted", "track_unmuted", "participant_attributes_changed"):
        room.on(ev, _follow_input)
    _follow_input()
    # Weitere Menschen im Call (extrahumans.py): eigener STT-Strom je weiterem hörbarem Menschen, Mitschrift an alle,
    # Finals auch an die Agenten. NACH follow_input registriert, damit `linked` stimmt (wie im alten Worker).
    from .extra import wire_extra_humans

    wire_extra_humans(room, session, st, publish=publish, call_tx=call_tx, stt_hook=billing.stt_hook,
                      add_shutdown=ctx.add_shutdown_callback)
    _human_state()   # Zustand der schon verbundenen Menschen (Attribute aus einem früheren Worker)
    logger.info("[delta2] gestartet room=%s agenten=%d", room.name, len(st.agents))
    if st.silent():   # niemand hört zu (Review #984): kein Gruß ins Leere
        logger.info("[delta2] gruss ausgelassen grund=muted")
        return
    with contextlib.suppress(Exception):
        await session.say(GREETING_EN if call_lang.is_en() else GREETING, add_to_chat_ctx=True)


def build_worker_options() -> WorkerOptions:
    from .. import (
        abnahme_role,  # Räume der Abnahme (Präfix abn-) nimmt dieser Worker nie an
        procctl,  # Drain, Last, ein Idle-Prozess, freier Health-Port wie die anderen Worker (#963 F4)
    )

    return WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=_prewarm, agent_name=AGENT_NAME,
                         request_fnc=abnahme_role.request_job, **procctl.worker_option_kwargs())


def main() -> None:
    from .. import procctl

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    server = AgentServer.from_server_options(build_worker_options())
    server.on("worker_registered", procctl.notify_ready)   # Type=notify wie die anderen Worker
    cli.run_app(server)


if __name__ == "__main__":
    main()
