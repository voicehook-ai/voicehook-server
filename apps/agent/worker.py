"""LiveKit worker — joins dispatched rooms as `voice-ai`.

PR-5 wires the full mouthpiece: connect → start AgentSession(stt+tts+llm) →
bind operator.* data-channel handlers → RelayAgent.on_user_turn_completed
raises StopResponse so the model never produces a turn on its own.

Run locally:
    python -m agent.worker dev   # connects to LIVEKIT_URL with API creds
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import time
import types
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from livekit import rtc
from livekit.agents import (
    AgentServer,
    AutoSubscribe,
    JobContext,
    WorkerOptions,
    cli,
    room_io,
)

from . import budget, freetier, humans, procctl, selfhost_tts, turntiming
from . import lang as call_lang
from . import power as _power
from . import solo as solo_mode
from . import v5mode as _v5mode
from .billing import db as billing_db
from .billing import founder_bonus
from .billing import pricing as billing_pricing
from .handover import takeover_from_metadata
from .llm import build_llm
from .llmguard import KeepAliveSession, LLMFailureGuard
from .pronounce import tts_transform
from .relay import (
    RelayAgent,
    build_relay_handlers,
    default_persona,
    low_balance_announcement,
    payer_thanks,
    publish_notice,
    speak_notice,
    topic_dispatch,
)
from .visual import tts_tag_filter
from .voice import apply_keyterms, build_stt, build_tts, preload_modules, session_tts, warm_tts

logger = logging.getLogger("voicehook.worker")

REACH_TICK_S = 2.0  # Takt für operator.alive (Agent hört nicht mehr zu -> fester Satz)

AGENT_NAME = os.environ.get("VOICEHOOK_AGENT_NAME", "voice-ai")

# ---------------------------------------------------------------------------
# Kostenschutz (Produktentscheidung 04.10.): Nutzer-Calls haben KEINE Maximaldauer. Den Schutz
# tragen Leerlauf-Ende (kein Mensch im Raum, immer an), Gratis-Limit/Guthaben und das
# Live-Monatsbudget. VH_MAX_CALL_SECONDS ist ein optionaler Admin-Deckel: leer, 0,
# negativ oder ungültig = kein Deckel. Der Leerlauf-Schutz lässt sich nicht abschalten
# (ungültig / <=0 -> Default).
# ---------------------------------------------------------------------------
DEFAULT_IDLE_NO_HUMAN_SECONDS = humans.DEFAULT_NO_HUMAN_SECONDS  # 120 s, eine Quelle
MAX_CALL_ANNOUNCEMENT = "Maximale Gesprächsdauer erreicht. Ich beende den Call."
LIVE_BUDGET_ANNOUNCEMENT = "Das Live-Budget für diesen Monat ist aufgebraucht. Ich beende den Call."
WALLET_EMPTY_ANNOUNCEMENT = "Dein Guthaben ist aufgebraucht. Ich beende den Call."
FREE_LIMIT_ANNOUNCEMENT = "Dein Gratis-Verbrauch für heute ist um. Lade Guthaben auf."
REVIEW_BUDGET_ANNOUNCEMENT = "Das Demo-Budget ist aufgebraucht. Ich beende den Call."
# Call endet, weil Kontingent bzw. Guthaben aus ist: offene says bekommen say_status quota
QUOTA_END_REASONS = frozenset({"live_budget", "wallet_empty", "free_limit", "review_budget"})
# Call-Sprache Englisch (lang.py): dieselben Ansagen, _announce übersetzt beim Sprechen
ANNOUNCEMENTS_EN = {
    MAX_CALL_ANNOUNCEMENT: "Maximum call length reached. I'm ending the call.",
    LIVE_BUDGET_ANNOUNCEMENT: "The live budget for this month is used up. I'm ending the call.",
    WALLET_EMPTY_ANNOUNCEMENT: "Your credit is used up. I'm ending the call.",
    FREE_LIMIT_ANNOUNCEMENT: "Your free usage for today is used up. Please top up your credit.",
    REVIEW_BUDGET_ANNOUNCEMENT: "The demo budget is used up. I'm ending the call.",
}


def announcement(text: str) -> str:
    """Feste Ansage in der Call-Sprache (Deutsch unverändert)."""
    return ANNOUNCEMENTS_EN.get(text, text) if call_lang.is_en() else text
DEFAULT_FREE_TICK_SECONDS = 5.0  # Prüftakt der Restzeit-Warnung (LowBalanceWatch)
# Vorwarnung (Produktentscheidung 01.10.): reichen Gratis-Rest + Guthaben bei aktuellem Verbrauch
# noch höchstens so lange, einmal pro Call operator.notice + Ansage.
DEFAULT_LOW_BALANCE_WARN_SECONDS = 60.0  # Vorwarnung ca. 60 s vor dem Ende (Produktentscheidung 10.10.)
DEFAULT_BURN_WINDOW_SECONDS = 180.0     # gleitender Verbrauch der letzten 3 Minuten
DEFAULT_BURN_MIN_SPAN_SECONDS = 20.0    # ab 20 s Beobachtung hochrechnen (60-s-Warnung)
DEFAULT_BURN_SHORT_SECONDS = 60.0       # konservativ: der höhere Verbrauch aus 3 min und 1 min
# Every teardown step is bounded so the teardown itself can never hang.
TEARDOWN_STEP_TIMEOUT = 10.0
IDLE_RECHECK_S = 5.0  # Frist ohne Menschen neu bewerten (Agenten gehen/kommen während der Frist)

# Non-human identities — mirrors vhPresenceSlotFor() in web/voice.html:
# voice-ai worker (`voice-ai`, `agent-AJ_*`) and senior CLIs (claude-*, hermes-*, …).
_NON_HUMAN_IDENTITY = humans.NON_HUMAN_IDENTITY  # eine Quelle mit dem HTTP-Janitor


def speaker_owner(participant: Any) -> bool:
    """Spricht der Besitzer des Raums? Nur das vom Server signierte Attribut vh.owner=1 zählt
    (voiceauth.is_owner_attr), nie Name oder Label; fehlt es, False (fail-closed). Für Agenten auf
    Kundenservern (Team 10.11., voicehook-agents PR 54): sie hören nur auf den Besitzer und eigene Agenten."""
    from collections.abc import Mapping  # noqa: PLC0415

    from . import voiceauth  # noqa: PLC0415

    attrs = getattr(participant, "attributes", None) if participant is not None else None
    return isinstance(attrs, Mapping) and voiceauth.is_owner_attr(dict(attrs))


LEDGER_TICK_S = 15.0   # Buchhaltung prüfen (Senden höchstens alle ledger.LEDGER_MIN_GAP_S)


def is_operator_agent(participant: Any) -> bool:
    """Externer Agent (Operator): der Server markiert dessen Token mit vh.role=agent
    (server.py, invite=1-Zweig von /token)."""
    attrs = getattr(participant, "attributes", None) or {}
    return attrs.get("vh.role") == "agent"


def is_hidden_caretaker(participant: Any) -> bool:
    """Hausmeister eines verbundenen Rechners, ausgeblendet (signiertes vh.caretaker=hidden,
    device_routes.py): seine Pakete gelten wie die eines Agenten (Helfer-Boards, Kanban), aber
    er ist für Delta und die Menschen nicht da: keine Ansage, keine Stimme, nie Lead, nicht in
    der Teilnehmerliste. Sichtbar (Testphase, vh.caretaker=visible) zählt er wie ein Agent."""
    attrs = getattr(participant, "attributes", None) or {}
    return attrs.get("vh.role") == "agent" and attrs.get("vh.caretaker") == "hidden"


def is_visible_operator(participant: Any) -> bool:
    """Agent, der für Delta und die Menschen anwesend ist (ohne ausgeblendeten Hausmeister)."""
    return is_operator_agent(participant) and not is_hidden_caretaker(participant)


def operator_agent_present(room: Any) -> bool:
    return any(is_visible_operator(p) for p in room.remote_participants.values())


def operator_agent_name(room: Any) -> str | None:
    """Sprechbarer Name des zuletzt beigetretenen Agenten (label/vh.name, LK-Name, Modell).

    remote_participants hält die Join-Reihenfolge, der letzte Agent gewinnt. Ohne
    aussprechbaren Namen None, die Prompts sagen dann "dein Agent".
    """
    from .participants import operator_spoken_name

    agents = [p for p in room.remote_participants.values() if is_visible_operator(p)]
    if not agents:
        return None
    return operator_spoken_name(agents[-1])   # label -> LK-Name -> Modell, nie die Identität


DELTA_SPEAKER = "Delta"


def operator_speaker(room: Any, identity: str | None, known: dict | None = None) -> str | None:
    """Anzeigename des Operators `identity` (vh.name, LK-Name, Identität) für das Transkript.

    `known` (Identität -> zuletzt gesehener Name) deckt Zeilen ab, die erst ankommen, wenn
    der Operator schon weg ist (Abschied, Rejoin mit neuer Identität): dann gilt der
    zuletzt gesehene Name genau dieser Identität, nie der eines anderen Operators.
    """
    from .participants import operator_name

    p = room.remote_participants.get(identity) if identity else None
    if p is None:
        return (known or {}).get(identity) if identity else None
    name = operator_name(p)
    if known is not None:
        known[identity] = name
    return name


def operator_line_speaker(room: Any, op: str | None, known: dict | None = None) -> str:
    """`speaker` einer Transkriptzeile role=operator, allein aus `op` abgeleitet (aktueller
    oder zuletzt gesehener Name dieser Identität, sonst "Agent"). Nie Text, Vorgängerzeile
    oder "zuletzt beigetretener Agent": das beschriftete Sätze mit dem Namen eines anderen
    Operators."""
    return (operator_speaker(room, op, known) if op else None) or "Agent"


def user_speaker(room: Any) -> str | None:
    """Name des Menschen für `transcript` role=user: nur wenn genau ein Mensch da ist und
    sein Name bekannt ist (eigener Name oder vh.user eines Agenten)."""
    people = room_people(room)
    from .participants import is_human_kind  # noqa: PLC0415

    humans = [label for _i, label, kind in people if is_human_kind(kind)]
    from .participants import NAMELESS

    if len(humans) != 1 or humans[0] == NAMELESS:
        return None
    return humans[0]


def linked_human_speaker(room: Any, session: Any) -> str | None:
    """Mehrere Menschen im Call (Produktentscheidung 17.10.): transkribiert wird nur der Mensch, an dem
    RoomIO hängt; sein Name (falls bekannt) trennt die Mitschrift-Blöcke je Sprecher."""
    linked = getattr(getattr(session, "_room_io", None), "linked_participant", None)
    ident = getattr(linked, "identity", None)
    if not ident:
        return None
    from .participants import NAMELESS, is_human_kind  # noqa: PLC0415

    for i, label, kind in room_people(room):
        if i == ident and is_human_kind(kind) and label != NAMELESS:
            return label
    return None


def room_people(room: Any) -> list:
    """Teilnehmerliste ohne Delta (participants.participants), gleiche is_human-Logik."""
    from .participants import participants

    return participants(room, is_human=is_human, is_operator=is_visible_operator)


def diff_events(before: list, after: list) -> list[str]:
    from .participants import diff_events as _diff

    return _diff(before, after)


def operator_user_name(room: Any) -> str | None:
    """Name des Nutzers, wie ihn der zuletzt beigetretene Agent meldet (vh.user, CLI
    --username). Gleiche Bereinigung wie der Agentenname; ohne Angabe None."""
    from .guide import agent_display_name

    agents = [p for p in room.remote_participants.values() if is_visible_operator(p)]
    if not agents:
        return None
    attrs = getattr(agents[-1], "attributes", None) or {}
    return agent_display_name(attrs.get("vh.user") or "")


def _positive_env_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def max_call_seconds() -> float | None:
    """Optionaler Admin-Deckel (VH_MAX_CALL_SECONDS); Default None = unbegrenzt."""
    raw = os.environ.get("VH_MAX_CALL_SECONDS", "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning("VH_MAX_CALL_SECONDS=%r ungültig, kein Deckel", raw)
        return None
    return value if math.isfinite(value) and value > 0 else None


EXEMPT_CREATOR_MAX_S = 4 * 3600.0   # Auflage #1135: harte Höchstdauer ungezählter Ersteller-Räume


def call_cap_seconds(admin_cap: float | None, creator_exempt: bool) -> float | None:
    """Höchstdauer des Calls: der Admin-Deckel (VH_MAX_CALL_SECONDS, sonst None = unbegrenzt); ein Agent-Call
    eines ausgenommenen Erstellers, ohne Login geöffnet, endet spätestens nach EXEMPT_CREATOR_MAX_S."""
    if not creator_exempt:
        return admin_cap
    return EXEMPT_CREATOR_MAX_S if admin_cap is None else min(admin_cap, EXEMPT_CREATOR_MAX_S)


def idle_no_human_seconds() -> float:
    return humans.no_human_seconds()


def idle_no_human_agent_seconds() -> float:
    return humans.agent_no_human_seconds()


def is_waiting_agent(participant: Any) -> bool:
    """Operator/Bridge-Agent (nicht Delta-Worker, nicht Mensch): verlängert die Frist."""
    if getattr(participant, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
        return False
    return not is_human(participant)


def left_deliberately(participant: Any) -> bool:
    """Mensch hat selbst aufgelegt (LiveKit CLIENT_INITIATED: Auflegen, Tab zu, Reload).
    Netzabbruch/Laptop-Schlaf kommen als CONNECTION_TIMEOUT, SIGNAL_CLOSE usw."""
    reason = getattr(participant, "disconnect_reason", None)
    return reason == rtc.DisconnectReason.CLIENT_INITIATED


def other_voice_agent(room: Any, takeover: str = "") -> str | None:
    """Identity eines anderen Delta-Workers (LiveKit kind AGENT), der beim eigenen Connect
    schon im Raum war, sonst None. `takeover`: der Delta, den dieser Job ablöst (Deploy,
    handover.py: make-before-break), zählt nicht, er wird gleich hart gestoppt."""
    me = getattr(getattr(room, "local_participant", None), "identity", None)
    for p in (getattr(room, "remote_participants", None) or {}).values():
        if getattr(p, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT and p.identity not in (me, takeover):
            return p.identity
    return None


def is_human(participant: Any) -> bool:
    """True for a remote participant that is (probably) a person.

    Agent-kind participants, operator agents (vh.role=agent, free-form identity
    like `inhaber-laptop`) and known bot identities are not human. Unknown
    identities count as human (never cut a real person).
    """
    if getattr(participant, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
        return False
    if is_operator_agent(participant):
        return False
    return humans.is_human(getattr(participant, "identity", "") or "", None,
                           getattr(participant, "attributes", None) or {})


def _mark_room_ended(room: str, reason: str) -> None:
    from . import callstate, freetier

    freetier.mark_room_ended(room, reason)
    callstate.delete(room)  # Call vorbei: gesicherte Entscheidungen/Boards weg


# Rücknahme per Werkzeug decide_undo nur, wenn die letzte Äußerung das selbst sagt
_UNDO_WORD = re.compile(r"zurück|zurueck|rückgängig|rueckgaengig|widerruf|undo|take (?:it|that) back|revert",
                        re.IGNORECASE)
BOARDS_SAVE_S = 1.0   # Board-Cache höchstens so oft schreiben (Feed-Pakete kommen dicht)


def _build_qnet(room, dec_hub, session, live_mode: bool):  # noqa: ANN001, ANN202
    """Sicherheitsnetz (question_check.py) eines Calls; None, wenn aus (VOICEHOOK_QCHECK=off) oder
    ohne Gemini-Schlüssel. Kostenarm: Vorfilter, kleinstes Modell, Rate-Limit, Call-/Tagesbudget."""
    from . import question_check as qc
    from .decisions import chip_label

    if not qc.enabled() or not os.environ.get("GOOGLE_API_KEY"):
        logger.info("[qcheck] off")
        return None
    try:
        classify = qc.gemini_classifier()
    except Exception as e:  # noqa: BLE001  ohne Modell kein Netz, der Call läuft normal
        logger.warning("[qcheck] model: %s", type(e).__name__)
        return None

    async def _send(op: str, payload: dict) -> bool:
        try:
            await room.local_participant.publish_data(
                payload=json.dumps(payload, ensure_ascii=False).encode("utf-8"), topic=qc.TOPIC_CHECK,
                reliable=True, destination_identities=[op])
        except Exception as e:  # noqa: BLE001
            logger.warning("[qcheck] publish: %s", type(e).__name__)
            return False
        return True

    async def _draft(p):  # noqa: ANN001, ANN202
        # Aus Status-/Feed-Text entsteht NIE automatisch eine Karte (Produktentscheidung 26.10., Karten 19/27/28
        # unverständlich). Karten gibt es nur per explizitem decide mit Frage und context.
        return None

    def _label(op: str) -> str:
        peer = room.remote_participants.get(op)
        return chip_label(peer) if peer is not None else op

    net = qc.Net(classify=classify, send=_send, draft=_draft,
                 has_open=dec_hub.board.has_open_from, known=dec_hub.board.questions_from,
                 topics=dec_hub.board.topics_from, label=_label,
                 stable_s=qc.env_float("VOICEHOOK_QCHECK_STABLE_S", qc.STABLE_S),
                 day=qc.DayBudget(int(qc.env_float("VOICEHOOK_QCHECK_PER_DAY", qc.PER_DAY))),
                 wait_s=qc.env_float("VOICEHOOK_QCHECK_WAIT_S", qc.WAIT_S),
                 timeout_s=qc.env_float("VOICEHOOK_QCHECK_TIMEOUT_S", qc.TIMEOUT_S),
                 min_gap_s=qc.env_float("VOICEHOOK_QCHECK_MIN_GAP_S", qc.MIN_GAP_S),
                 per_call=int(qc.env_float("VOICEHOOK_QCHECK_PER_CALL", qc.PER_CALL)))
    dec_hub.on_agent_decide = net.on_decide

    def _announce(it) -> None:  # noqa: ANN001
        if solo_mode.is_solo():
            return   # Solo: Deltas Entscheidungs-Kanal sagt neue Fragen schon an (decisions_changed)
        if _v5mode.blocks("qcheck-karte"):   # v5: Karte nur anzeigen, nie ansagen
            return
        line = qc.announce_sentence(it.who(), it.number)
        try:
            if live_mode:
                session.generate_reply(instructions=f'Say exactly this one sentence: "{line}"')
            else:
                session.say(line, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[qcheck] announce: %s", type(e).__name__)

    dec_hub.on_auto = _announce
    lp = getattr(room, "local_participant", None)
    reg = getattr(lp, "register_rpc_method", None)
    if callable(reg):
        async def _rpc(data) -> str:  # noqa: ANN001
            caller = str(getattr(data, "caller_identity", "") or "")
            try:
                req = json.loads(getattr(data, "payload", "") or "{}")
            except (ValueError, TypeError):
                req = None
            return json.dumps(net.rpc_answer(caller, req))

        with contextlib.suppress(Exception):
            reg(qc.RPC_CHECK, _rpc)
    logger.info("[qcheck] on model=%s", qc.model_name())
    return net


def _arm_say_resume(room: Any, takeover: str, handlers: Any, savers: dict, live: bool) -> None:
    """Handover (Karte 135, sayresume.py): eine beim harten Stopp abgerissene operator.say des
    alten Deltas ab Satzanfang nachholen, sobald er weg ist; danach die eigene laufende say
    sichern (Teil say_inflight, mit den anderen Savern: Flush beim Stopp, Löschen am Call-Ende).
    Live spricht abgebrochene says nie nach: dort nichts."""
    from . import callstate, sayresume

    if live or getattr(handlers, "set_say_tracker", None) is None:
        return
    name = str(getattr(room, "name", "") or "")
    saver = savers[sayresume.PART] = callstate.Saver(name, sayresume.PART, delay=0.3)
    sayresume.arm(room, takeover, load=lambda: callstate.load(name, sayresume.PART),
                  resume=handlers.resume_say,
                  enable=lambda: handlers.set_say_tracker(sayresume.Inflight(saver.put)))


def _restore_call_state(room: Any, board_cache: Any, dec_hub: Any, notes: Any = None,
                        abilities: Any = None) -> dict:
    """Gesicherten Call-Zustand (callstate.py) laden, Speicher-Hooks setzen, nach dem Laden
    an die Menschen im Raum ausspielen. -> {"decisions": Saver, "boards": Saver[, "delta_notes"]}.
    `notes`: deltanotes.Store (Regeln/Fakten des Operators für Delta)."""
    from . import callstate

    name = str(getattr(room, "name", "") or "")
    savers = {"decisions": callstate.Saver(name, "decisions"),
              "boards": callstate.Saver(name, "boards", delay=BOARDS_SAVE_S)}
    peers = list((getattr(room, "remote_participants", None) or {}).values())
    ops = {p.identity for p in peers if is_operator_agent(p)}
    n_dec = n_board = 0
    try:
        n_dec = dec_hub.restore(callstate.load(name, "decisions"))
        n_board = board_cache.load_dict(callstate.load(name, "boards"), present=ops)
    except Exception as e:  # noqa: BLE001  nie den Call-Start stören
        logger.warning("[callstate] restore room=%s: %s", name, type(e).__name__)
    if notes is not None:
        savers["delta_notes"] = callstate.Saver(name, "delta_notes")
        try:
            n_notes = notes.restore(callstate.load(name, "delta_notes"))
        except Exception as e:  # noqa: BLE001
            n_notes = 0
            logger.warning("[callstate] restore delta_notes room=%s: %s", name, type(e).__name__)
        notes.on_persist = savers["delta_notes"].put
        if n_notes:
            logger.info("[callstate] room=%s restored delta_notes=%d", name, n_notes)
    if abilities is not None:   # Fähigkeiten der Teilnehmer (abilities.py): bis Call-Ende, auch über Neustart
        from .abilities import PART as _ABIL_PART

        savers[_ABIL_PART] = callstate.Saver(name, _ABIL_PART)
        try:
            n_abil = abilities.restore(callstate.load(name, _ABIL_PART))
        except Exception as e:  # noqa: BLE001
            n_abil = 0
            logger.warning("[callstate] restore abilities room=%s: %s", name, type(e).__name__)
        abilities.on_persist = savers[_ABIL_PART].put
        if n_abil:
            logger.info("[callstate] room=%s restored abilities=%d", name, n_abil)
        if (n_abil or len(abilities)) and callable(abilities.on_new):   # auch aus dem Konto vorgeladene
            abilities.on_new()
    dec_hub.on_persist = savers["decisions"].put
    board_cache.on_change = lambda: savers["boards"].put(board_cache.to_dict)
    if n_dec or n_board:
        logger.info("[callstate] room=%s restored decisions=%d board_packets=%d", name, n_dec, n_board)
        humans = [p.identity for p in peers if is_human(p)]

        async def _republish() -> None:
            with contextlib.suppress(Exception):
                await dec_hub.republish()
            for ident in humans:
                with contextlib.suppress(Exception):
                    await board_cache.replay_to(room, ident)
            for op in ops:   # Ereignisse, die vor dem Neustart nicht mehr ankamen
                dec_hub.on_operator_connected(op)

        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_republish())
    return savers


class CallGuard:
    """Enforces the per-call cost caps for one voice-ai job.

    - optional admin cap: after `max_seconds` (None = no cap, the default) announce
      briefly, end the session, delete the room.
    - idle cap: no human in the room for `idle_seconds` (Reconnect-Frist) → end the
      call, mark it ended and delete the room: everybody leaves, operators included
      (Produktentscheidung 04.10.: "Sessions ohne Mensch immer beenden"). Wait operators (Bridge,
      Claude) in the room and the last human dropped unexpectedly (not CLIENT_INITIATED)
      → `agent_idle_seconds` instead (07.10.: Laptop-Schlaf, 300 s).
    - any other session close (e.g. linked participant left) → leave the room
      (and delete it when no human is left), so voice-ai never lingers.
    Every end logs exactly one structured `call_end` line (reason + duration).
    """

    def __init__(
        self,
        ctx: Any,
        session: Any,
        *,
        max_seconds: float | None,
        idle_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        live: bool = False,
        on_end: Callable[[], Any] | None = None,
        mark_ended: Callable[[str, str], Any] | None = None,
        agent_idle_seconds: float | None = None,
        on_quota: Callable[[str], Any] | None = None,
    ) -> None:
        self._live = live
        self._on_quota = on_quota  # Kontingent-Ende: offene says ehrlich verwerfen (relay.quota_drop)
        self._mark_ended = mark_ended  # Raum endgültig beendet merken (Server: 410, nie neu anlegen)
        self._on_end = on_end  # z. B. Wallet-Bindung schließen; läuft vor shutdown, nie blockierend
        self._ctx = ctx
        self._session = session
        self._max_seconds = max_seconds
        self._idle_seconds = idle_seconds
        self._agent_idle_seconds = agent_idle_seconds if agent_idle_seconds is not None else idle_seconds
        # Letzter Mensch ist unerwartet weg (Netz/Schlaf). Start ohne Menschen zählt nicht.
        self._last_left_unexpected = False
        self._idle_since: float | None = None
        self._end_grace: float | None = None
        self._clock = clock
        self._started_at = clock()
        self._ended = False
        self._max_task: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None
        self._end_task: asyncio.Task | None = None
        self.end_reason: str | None = None

    # -- wiring -------------------------------------------------------------
    def start(self) -> None:
        room = self._ctx.room
        room.on("participant_connected", self._on_participant_connected)
        room.on("participant_disconnected", self._on_participant_disconnected)
        self._session.on("close", self._on_session_close)
        if self._max_seconds:  # None/0 = kein Deckel: kein Timer, Call läuft unbegrenzt
            self._max_task = asyncio.create_task(self._max_duration_timer())
        self._reevaluate_idle()

    def human_count(self) -> int:
        return sum(1 for p in self._ctx.room.remote_participants.values() if is_human(p))

    @property
    def ended(self) -> bool:
        return self._ended

    # -- events -------------------------------------------------------------
    def _on_participant_connected(self, participant: Any) -> None:
        self._reevaluate_idle()

    def _on_participant_disconnected(self, participant: Any) -> None:
        if is_human(participant):
            self._last_left_unexpected = not left_deliberately(participant)
        self._reevaluate_idle()

    def waiting_agents(self) -> int:
        return sum(1 for p in self._ctx.room.remote_participants.values() if is_waiting_agent(p))

    def idle_grace(self) -> float:
        """Aktuell geltende Frist ohne Menschen (dynamisch: Agenten können gehen)."""
        return humans.grace_seconds(agents=self.waiting_agents() > 0,
                                    deliberate=not self._last_left_unexpected,
                                    base=self._idle_seconds, with_agents=self._agent_idle_seconds)

    def _on_session_close(self, ev: Any) -> None:
        reason = getattr(getattr(ev, "reason", None), "value", None) or str(
            getattr(ev, "reason", "unknown")
        )
        self._schedule_end(f"session_close:{reason}", delete_room=False)

    # -- timers -------------------------------------------------------------
    def _reevaluate_idle(self) -> None:
        if self._ended:
            return
        if self.human_count() > 0:
            self._idle_since = None
            if self._idle_task is not None:
                self._idle_task.cancel()
                self._idle_task = None
        elif self._idle_task is None:
            self._idle_since = asyncio.get_running_loop().time()  # gleiche Uhr wie asyncio.sleep
            self._idle_task = asyncio.create_task(self._idle_timer())

    async def _idle_timer(self) -> None:
        loop = asyncio.get_running_loop()
        since = self._idle_since if self._idle_since is not None else loop.time()
        while True:
            grace = self.idle_grace()
            remaining = since + grace - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(remaining, IDLE_RECHECK_S))
        if self.human_count() == 0:
            self._end_grace = grace
            # sichtbar, welche Frist galt (Review Team 15.11.): unexpected = Verbindung weg, deliberate = aufgelegt
            self._end_grace_kind = "unexpected" if self._last_left_unexpected else "deliberate"
            # Produktentscheidung 04.10.: "Sessions ohne Mensch immer beenden." Frist abgelaufen ->
            # Raum weg, alle raus (auch Claude/Operatoren), nie ein Geister-Call
            # (Vorfall drift-quartz-ember-3DL3). Rückkehr in der Frist bricht den Timer ab.
            await self.end("idle_no_human", delete_room=True)
        else:
            self._idle_task = None

    async def _max_duration_timer(self) -> None:
        await asyncio.sleep(self._max_seconds or 0)
        await self.end("max_duration", delete_room=True, announce=MAX_CALL_ANNOUNCEMENT)

    # -- teardown -----------------------------------------------------------
    def _schedule_end(self, reason: str, *, delete_room: bool) -> None:
        if self._ended or self._end_task is not None:
            return
        self._end_task = asyncio.create_task(self.end(reason, delete_room=delete_room))

    async def end(self, reason: str, *, delete_room: bool, announce: str | None = None) -> None:
        """Idempotent, bounded teardown: announce → close session → delete room → leave job."""
        if self._ended:
            return
        self._ended = True
        self.end_reason = reason
        current = asyncio.current_task()
        for task in (self._max_task, self._idle_task):
            if task is not None and task is not current:
                task.cancel()
        duration = self._clock() - self._started_at
        room_name = getattr(self._ctx.room, "name", "")
        logger.info(
            "call_end %s",
            json.dumps(
                {
                    "event": "call_end",
                    "reason": reason,
                    "duration_s": round(duration, 1),
                    "room": room_name,
                    "job": getattr(getattr(self._ctx, "job", None), "id", ""),
                    "humans": self.human_count(),
                    "delete_room": delete_room,
                    "max_s": self._max_seconds,
                    "idle_s": self._idle_seconds,
                    "grace_s": self._end_grace,
                    "grace": getattr(self, "_end_grace_kind", None),   # unexpected | deliberate | None (kein Leerlauf-Ende)
                }
            ),
        )
        if reason in QUOTA_END_REASONS and self._on_quota is not None:
            try:
                self._on_quota(reason)
            except Exception as e:  # noqa: BLE001
                logger.warning("[call_guard] on_quota failed: %r", e)
        try:
            if announce:
                await self._bounded("announce", self._announce(announce))
            if not reason.startswith("session_close:"):
                # Browser beendet den Call sofort (Produktentscheidung 02.10.: "jetzt bin ich alleine
                # da und warte"), statt auf das Raum-Löschen bzw. einen Timeout zu hoffen.
                await self._bounded("call_end_topic", self._publish_call_end(reason))
                await self._bounded("session_close", self._session.aclose())
            if delete_room:
                self._record_ended(room_name, reason)  # vor dem Löschen: kein Token mehr dazwischen
                await self._bounded("delete_room", self._ctx.delete_room(room_name))
        finally:
            if self._on_end is not None:
                try:
                    self._on_end()  # kurzer SQLite-Schreibzugriff, Fehler nie bis shutdown durchreichen
                except Exception as e:  # noqa: BLE001
                    logger.warning("[call_guard] on_end failed: %r", e)
            self._ctx.shutdown(reason=f"call_guard:{reason}")

    def _record_ended(self, room_name: str, reason: str) -> None:
        if self._mark_ended is None or not room_name:
            return
        try:
            self._mark_ended(room_name, reason)  # kurzer SQLite-Schreibzugriff
        except Exception as e:  # noqa: BLE001
            logger.warning("[call_guard] mark_ended failed: %r", e)

    async def _publish_call_end(self, reason: str) -> None:
        msg: dict[str, Any] = {"reason": reason}
        if self._end_grace is not None:  # Bridge/Agenten: "seit X s kein Mensch"
            msg["grace_s"] = round(self._end_grace)
            msg["grace"] = getattr(self, "_end_grace_kind", "deliberate")
            msg["message"] = humans.ended_message(reason, self._end_grace)
        payload = json.dumps(msg).encode()
        await self._ctx.room.local_participant.publish_data(
            payload=payload, topic=TOPIC_CALL_END, reliable=True
        )

    async def _announce(self, text: str) -> None:
        if self._live:  # Realtime-Modell hat kein TTS für say(); [System]-Turn, nie instructions=
            from .live import live_notice_user_input

            handle = self._session.generate_reply(
                user_input=live_notice_user_input(announcement(text)), allow_interruptions=False
            )
        else:
            handle = self._session.say(announcement(text), allow_interruptions=False)
        await handle.wait_for_playout()

    async def _bounded(self, step: str, aw: Any) -> None:
        try:
            await asyncio.wait_for(aw, timeout=TEARDOWN_STEP_TIMEOUT)
        except Exception as e:  # noqa: BLE001 — teardown must always reach shutdown
            logger.warning("[call_guard] %s failed: %r", step, e)


class WalletCharger:
    """Bucht echten Verbrauch x Faktor (+ MwSt) vom Wallet, das am Raum hängt.

    Die Zuordnung Raum -> Konto legt der HTTP-Server an (nur host-call / live-room,
    VOR dem Dispatch) in derselben SQLite-Datei; ohne Zuordnung bucht der Charger
    nichts (Call wie bisher). Ist die Zuordnung beendet (Call-Ende) oder abgelaufen
    (TTL), gilt der Raum als `refused`: der Worker lehnt ihn ab, nie läuft ein Call
    auf Kosten des Kontos weiter (Review 01.10. #1). Die Zuordnung wird genau EINMAL je Job gelesen: ein Raum
    ohne Wallet öffnet danach bei keinem Kostenereignis mehr die Datenbank.
    charge() liefert genau EINMAL True, sobald der Saldo <= 0 ist; ein Buchungsfehler
    bei gebundenem Konto zählt als leer (fail-closed).
    `exempt` (Owner/Operator-Raum oder Konto in VH_FREE_EXEMPT_ACCOUNTS): nie abbuchen,
    nie leer; "hätte gekostet" rechnet der Worker trotzdem (billed_ueur im Ledger).
    """

    def __init__(self, room: str, mode: str) -> None:
        self.room = room
        self.mode = mode  # "normal" | "live" -> Faktor 3 | 2
        self.price_mode = price_mode(mode)  # Live mit v5-Kette: Faktor wie Normal
        self.account: str | None = None
        self.exhausted = False
        self.refused = False
        self.exempt = False
        # Von DIESEM Job abgebucht (Obergrenze: das letzte Ereignis vor Saldo 0 kann gekappt
        # sein). Ledger nimmt min(dies, usage seit Job-Start), damit ein zweiter Job im selben
        # Raum (Handover) nie in dieser Zeile mitzählt.
        self.charged_ueur = 0
        self._looked_up = False

    def lookup(self) -> str | None:
        if not self._looked_up:
            self._looked_up = True
            try:
                bound = billing_db.room_binding(self.room)
            except Exception as e:  # noqa: BLE001
                logger.error("[wallet] lookup room=%s failed: %s", self.room, e)
                bound = None
            if bound and bound[2] == "active":
                self.account = bound[0]
                try:
                    if freetier.account_exempt(self.account):
                        self.exempt = True
                except Exception as e:  # noqa: BLE001
                    logger.error("[wallet] exempt check room=%s failed: %s", self.room, e)
            elif bound:
                self.refused = True  # Bindung beendet/abgelaufen: nicht auf dessen Kosten
        return self.account

    def refresh(self) -> str | None:
        """Bindung neu lesen, solange noch kein Konto zahlt: ein Mensch im Call hat
        "Mit meinem Guthaben weitermachen" geklickt (POST /api/room/pay). Die DB ist die
        Wahrheit, nicht das Datenpaket."""
        if self.account is None and not self.refused:
            self._looked_up = False
            self.lookup()
        return self.account

    def close(self) -> None:
        """Call-Ende: Bindung schließen (danach kein neuer Call auf Kosten des Kontos)."""
        if self.account is None:
            return
        try:
            billing_db.close_room(self.room)
        except Exception as e:  # noqa: BLE001
            logger.error("[wallet] close room=%s failed: %s", self.room, e)

    def is_empty(self) -> bool:
        acc = self.lookup()
        if acc is None or self.exempt:
            return False
        try:
            return billing_db.balance_ueur(acc) <= 0
        except Exception as e:  # noqa: BLE001
            logger.error("[wallet] balance account=%s failed: %s", acc, e)
            return True

    def charge(self, usd: float) -> bool:
        if usd <= 0:
            return False
        return self.charge_ueur(billing_pricing.charge_ueur(usd, self.price_mode), usd)

    def charge_ueur(self, ueur: int, usd: float) -> bool:
        """Brutto-Betrag `ueur` abbuchen (`usd` = zugehörige Anbieterkosten fürs Ledger)."""
        acc = self.lookup()
        if acc is None or ueur <= 0 or self.exhausted or self.exempt:
            return False
        try:
            left = billing_db.charge(acc, ueur, room=self.room, mode=self.mode, usd=usd)
            self.charged_ueur += ueur
        except Exception as e:  # noqa: BLE001
            logger.error("[wallet] charge account=%s failed: %s", acc, e)
            left = 0
        if left <= 0:
            self.exhausted = True
            return True
        return False


def free_tick_seconds() -> float:
    return _positive_env_seconds("VH_FREE_TICK_SECONDS", DEFAULT_FREE_TICK_SECONDS)


# Data-Topics an den Browser (web/voice.html): Call-Ende mit Grund, Gratis-Stand im Call.
TOPIC_CALL_END = "call_end"
TOPIC_FREE_STATE = "free.state"
TOPIC_PAYER = "vh.payer"  # Browser: Raum ist jetzt (auch) an mein Konto gebunden (POST /api/room/pay)

_FAIL_CLOSED_STATE = {"left_ueur": 0, "eur_left": 0.0, "eur_per_day": 0.0, "exempt": False,
                      "pot_empty": False, "reason": "read_error"}  # Gratis-DB unlesbar: leer


class FreeBudget:
    """Gratis-Topf (freetier.py, VH_FREE_EUR_PER_DAY pro UTC-Tag) eines Raums, VOR dem Guthaben.

    Liest die Merkmale des Raum-Erstellers EINMAL beim Start. Gebucht wird NUR aus
    echten Kostenereignissen (settle_cost, aus metrics_collected), nie aus Zeit:
    Stille ohne Kosten zählt nichts herunter (Bug Produktentscheidung 01.10.). Beim Start wird der
    Rest einmal gelesen; ist er schon 0, gilt dasselbe wie beim Leerwerden im Call:
      - Raum hat ein Wallet mit Saldo > 0: Gratis-Teil vorbei (`done`), ab jetzt
        bucht der WalletCharger, der Call läuft weiter;
      - sonst kurze Ansage + Call-Ende (Grund free_limit).
    Lese-/Schreibfehler der Gratis-Datenbank zählen als leer (fail-closed).
    """

    def __init__(self, room: str, mode: str, *, wallet: WalletCharger | None = None) -> None:
        self.room = room
        self.mode = mode
        self.price_mode = price_mode(mode)  # nur der Preisfaktor; Gratis-Zeit/Topf bleiben je mode
        self.keys: list[str] = []
        self.account: str | None = None  # Konto des angemeldeten Erstellers (free_rooms.account)
        self._task: asyncio.Task | None = None
        self._wallet = wallet
        self.known = False  # Raum steht in free_rooms (gezählt oder Admin-Ausnahme)
        self.exempt = False  # Admin-/Operator-Raum (free_rooms exempt): darf Rohkosten sehen
        self.creator_exempt = False  # Agent-Call eines ausgenommenen Erstellers, ohne Login geöffnet (#1135)
        self.counting = False  # Gratis-Teil läuft (geladen und noch nicht aufgebraucht)
        self.done = False      # Gratis-Teil aufgebraucht, Wallet zahlt weiter
        self.left_ueur: int | None = None  # Gratis-Rest als Kundenpreis-Äquivalent (µEUR, LowBalance)
        self.real_left_ueur: int | None = None  # Gratis-Rest in echten Kosten (freetier)
        self._cust_per_real: float | None = None  # Rest-Einheit -> Kundenpreis (letztes Ereignis)
        self._source = "ledger"  # freetier.cost_source() beim Laden: ledger | time
        self._last_t: float | None = None  # Zeit-Fallback: letzte Buchung (monotonic)
        self.unlimited = False  # Merkmal in VH_FREE_EXEMPT_KEYS: nie leer, nichts gebucht
        self.owner = False  # Raum-Merkmal in VH_FREE_EXEMPT_KEYS (Owner): keine Guthaben-Hinweise
        self.charged_ueur = 0  # tatsächlich aus dem Gratis-Topf gebucht (Kosten-Ledger)
        self._looked_up = False
        self._found: tuple[str, list[str]] | None = None
        # Topic free.state (Produktentscheidung 02.10.): die UI zeigt im Call genau den Wert, nach dem
        # dieser Worker entscheidet (freetier.free_state), nie einen eigenen /api/me-Stand.
        self.on_state: Callable[[dict], None] | None = None
        self.state: dict | None = None

    def load(self) -> bool:
        """True = Gratis-Raum mit aktiver Prüfung, wird gezählt. `known` sagt, ob der
        Raum überhaupt als Gratis-/Admin-Raum angelegt wurde (Lesefehler -> unbekannt),
        `exempt`, ob er ein Admin-/Operator-Raum ist (auch bei Gratis aus gelesen)."""
        found = self.lookup()
        if not freetier.enabled(self.mode) or not found or not found[1]:
            return False
        self.keys = found[1]
        self.counting = True
        self.unlimited = freetier.is_exempt(self.keys, self.account)  # VH_FREE_EXEMPT_*
        self._source = freetier.cost_source()
        self._last_t = time.monotonic()
        if self._source == "ledger":  # Rest in echten Kosten -> Kundenpreis: x Faktor x (1 + MwSt)
            self._cust_per_real = billing_pricing.factor(self.price_mode) * (1 + billing_pricing.vat_rate())
        return True

    def _set_left(self, real_left: int) -> None:
        self.real_left_ueur = real_left
        conv = self._cust_per_real
        self.left_ueur = None if conv is None else int(real_left * conv)

    def lookup(self) -> tuple[str, list[str]] | None:
        """free_rooms-Eintrag EINMAL lesen; setzt known/exempt (Lesefehler -> unbekannt)."""
        if self._looked_up:
            return self._found
        self._looked_up = True
        try:
            self._found = freetier.room_keys(self.room)
            self.account = freetier.room_account(self.room) if self._found else None
        except Exception as e:  # noqa: BLE001
            logger.error("[free] lookup room=%s failed: %s", self.room, e)
            self._found = None
            self.account = None
        self.known = self._found is not None
        self.exempt = self._found is not None and not self._found[1]
        # exempt mit Konto am Raum = Agent-Call eines ausgenommenen Erstellers (agent_call #1135); Admin-Räume
        # haben kein Konto. Folgen (Auflage): Deckel EXEMPT_CREATOR_MAX_S, Ledger "exempt_creator", keine
        # Rohkosten an den Browser (der Öffnende kann ein Fremder mit durchgereichtem Link sein).
        self.creator_exempt = self.exempt and self.account is not None
        # Owner (Produktentscheidung 02.10.: "Guthaben-Gedöns raus bei mir"): gilt auch, wenn der
        # Gratis-Teil nicht zählt (Live-Monatsbudget weg, Wallet zahlt).
        self.owner = self._found is not None and freetier.is_exempt(self._found[1], self.account)
        return self._found

    def refresh_account(self) -> bool:
        """free_rooms.account neu lesen (ein Ausnahme-Konto hat sich im Call still
        gebunden, POST /api/room/pay). True = jetzt unbegrenzt."""
        if self.account is None:
            try:
                self.account = freetier.room_account(self.room)
            except Exception as e:  # noqa: BLE001
                logger.error("[free] refresh room=%s failed: %s", self.room, e)
        if self.account is not None and freetier.is_exempt(self.keys, self.account):
            self.unlimited = True
            if self.known and self.keys:
                self.counting = True
        return self.unlimited

    def start(self, guard: CallGuard) -> None:
        self._task = asyncio.create_task(self._check_start(guard))

    def _read_state(self) -> dict:
        """freetier.free_state der Raum-Merkmale (DIE eine Rechnung); Fehler -> leer."""
        try:
            st = freetier.free_state(self.keys, account=self.account)
        except Exception as e:  # noqa: BLE001
            logger.error("[free] read room=%s failed: %s", self.room, e)
            st = dict(_FAIL_CLOSED_STATE)
        self._publish(st)
        return st

    def _publish(self, st: dict) -> None:
        self.state = st
        if self.on_state is not None:
            try:
                self.on_state({"eur_left": st["eur_left"], "eur_per_day": st["eur_per_day"],
                               "min_left": st.get("min_left"), "min_per_day": st.get("min_per_day"),
                               "exempt": bool(st["exempt"]), "reason": st["reason"]})
            except Exception as e:  # noqa: BLE001
                logger.debug("[free] state publish failed: %s", e)

    async def _check_start(self, guard: CallGuard) -> None:
        st = await asyncio.to_thread(self._read_state)
        left = int(st["left_ueur"])
        if st["exempt"]:
            self.unlimited = True
        if not self.counting or guard.ended:
            return  # inzwischen schon per Kostenereignis entschieden
        if self.real_left_ueur is None:
            self._set_left(left)
        if left > 0 or self.unlimited:
            return
        if await asyncio.to_thread(self.refresh_account):
            return
        self.counting = False
        wallet = self._wallet
        if wallet is not None:
            await asyncio.to_thread(wallet.refresh)
        if wallet is not None and wallet.account is not None and not (
            await asyncio.to_thread(wallet.is_empty)
        ):
            logger.info("[free] daily free budget used up in room=%s, wallet continues", self.room)
            self.done = True
            return
        logger.warning("[free] daily free budget used up in room=%s, ending call", self.room)
        await guard.end("free_limit", delete_room=True, announce=FREE_LIMIT_ANNOUNCEMENT)

    def take(self, ueur: int, real_ueur: int | None = None) -> int:
        """Kostenereignis aus dem Topf nehmen; liefert den Überhang als Kundenpreis (nicht
        gedeckt, ans Wallet). `real_ueur` = echte Kosten: persönlicher Tageswert und
        Monatsdeckel (freetier, seit 09.10. echte Kosten). Zeit-Fallback (kein Ledger):
        persönlich zählt die Zeit seit der letzten Buchung (höchstens FALLBACK_GAP_S).
        Wird der Topf dabei leer, endet `counting`."""
        if not self.counting or ueur <= 0:
            return max(0, ueur)
        personal = None
        if self._source == "time":
            now = time.monotonic()
            gap = min(freetier.FALLBACK_GAP_S, max(0.0, now - (self._last_t or now)))
            self._last_t = now
            personal = freetier.time_ueur(gap, self.mode)
            if personal > 0:  # Rest-Umrechnung aus dem aktuellen Verhältnis Kosten/Zeit
                self._cust_per_real = ueur / personal
        elif real_ueur:
            self._cust_per_real = ueur / real_ueur
        try:
            taken, _ = freetier.consume_ueur(self.keys, ueur, real_ueur=real_ueur, account=self.account,
                                             personal_ueur=personal)
            # Entscheidung UND Anzeige aus derselben Rechnung wie /api/me (free_state).
            st = self._read_state()
        except Exception as e:  # noqa: BLE001
            logger.error("[free] book room=%s failed: %s", self.room, e)
            taken = 0
            st = dict(_FAIL_CLOSED_STATE)
            self._publish(st)
        left = int(st["left_ueur"])
        if st["exempt"]:
            self.unlimited = True
        if not self.unlimited:  # Ausnahme bucht nichts (freetier.consume_ueur)
            self.charged_ueur += taken
        self._set_left(left)
        if left <= 0 and not self.unlimited:
            self.counting = False
        return ueur - taken


def settle_cost(free: FreeBudget | None, wallet: WalletCharger, usd: float) -> str | None:
    """Ein Kostenereignis verbuchen: erst Gratis-Topf, Überhang ans Wallet
    (Kundenpreis = billing_pricing.charge_ueur, wie der WalletCharger).
    Liefert den Grund fürs Call-Ende ("free_limit" | "wallet_empty") oder None."""
    if usd <= 0:
        return None
    if free is not None and free.counting:
        ueur = billing_pricing.charge_ueur(usd, getattr(wallet, "price_mode", wallet.mode))
        over = free.take(ueur, billing_pricing.real_ueur(usd))
        if free.counting:
            return None                    # ganz aus dem Gratis-Topf bezahlt
        # Topf ist mit diesem Ereignis leer geworden. Vor dem Ende die Bindung neu lesen
        # (F4GS 10.10.): Ausnahme-Konto still gebunden oder "mit meinem Guthaben weiter".
        if free.refresh_account():
            return None
        wallet.refresh()
        if wallet.account is None or wallet.exhausted or wallet.is_empty():
            return "free_limit"
        free.done = True                   # ab jetzt zahlt das Wallet
        if over > 0 and wallet.charge_ueur(over, usd * over / ueur):
            return "wallet_empty"
        return None
    if wallet.charge(usd):
        return "wallet_empty"
    return None


class LowBalanceWatch:
    """Einmal pro Call warnen, wenn Gratis-Rest + Guthaben bei aktuellem Verbrauch
    höchstens noch `warn_s` (Default 5 min) reichen.

    Restzeit = (Gratis-Rest + Guthaben) / Verbrauch, alles in µEUR. Gratis-Rest =
    FreeBudget.left_ueur, solange der Gratis-Teil läuft. Verbrauch = gleitender
    Brutto-Preis (echte Kosten x Faktor + MwSt, billing/pricing.py) der letzten
    `window_s` (3 min), erst ab `min_span_s` Beobachtung. Ohne Wallet zählt nur der Gratis-Rest; ein Raum ohne
    Gratis-Zählung und ohne Wallet wird nie gewarnt (nichts kann leer werden).
    Bei der Warnung: on_warn(Restsekunden, Payload) einmal.
    """

    def __init__(
        self,
        free: FreeBudget | None,
        wallet: WalletCharger,
        *,
        warn_s: float = DEFAULT_LOW_BALANCE_WARN_SECONDS,
        window_s: float = DEFAULT_BURN_WINDOW_SECONDS,
        min_span_s: float = DEFAULT_BURN_MIN_SPAN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.free = free
        self.wallet = wallet
        self.warn_s = warn_s
        self.window_s = window_s
        self.min_span_s = min_span_s
        self._clock = clock
        self._started = clock()
        self._costs: list[tuple[float, int]] = []
        self.warned = False
        self._task: asyncio.Task | None = None

    def add_cost(self, usd: float) -> None:
        if usd <= 0:
            return
        now = self._clock()
        self._costs.append((now, billing_pricing.charge_ueur(usd, getattr(self.wallet, "price_mode", self.wallet.mode))))
        cutoff = now - self.window_s
        while self._costs and self._costs[0][0] < cutoff:
            self._costs.pop(0)

    def burn_ueur_per_s(self) -> float | None:
        """Brutto-Verbrauch je Sekunde, None = noch zu kurz beobachtet. Konservativ: der
        höhere Wert aus dem Fenster (3 min) und der letzten Minute, damit die 60-s-Warnung
        bei steigendem Verbrauch nicht zu spät kommt."""
        now = self._clock()
        span = min(self.window_s, now - self._started)
        if span < self.min_span_s:
            return None
        cutoff = now - self.window_s
        rate = sum(u for t, u in self._costs if t >= cutoff) / span
        short = min(DEFAULT_BURN_SHORT_SECONDS, span)
        if short > 0:
            rate = max(rate, sum(u for t, u in self._costs if t >= now - short) / short)
        return rate

    def _free_ueur(self) -> int | None:
        if self.free is None or not (self.free.counting or self.free.done):
            return None
        if self.free.done:
            return 0
        return self.free.left_ueur

    def seconds_left(self) -> float | None:
        """Geschätzte Restzeit in s; None = unbekannt oder unbegrenzt."""
        free_u = self._free_ueur()
        if self.free is not None and self.free.counting and free_u is None:
            return None  # Gratis-Rest noch nicht gelesen
        acc = self.wallet.account
        if acc is None and free_u is None:
            return None
        bal = 0
        if acc is not None:
            try:
                bal = billing_db.balance_ueur(acc)
            except Exception as e:  # noqa: BLE001
                logger.error("[low-balance] balance account=%s failed: %s", acc, e)
                return None
        rate = self.burn_ueur_per_s()
        if not rate:
            return None  # Verbrauch noch unbekannt: lieber spät als falsch warnen
        return ((free_u or 0) + max(0, bal)) / rate

    def bonus_offer(self) -> bool:
        """Gründer-Bonus-Hinweis statt der normalen Vorwarnung (Produktentscheidung 21.10.): nur im
        Gratis-Teil ohne Guthaben dahinter, Bonus gültig und das Konto des Raums (falls es
        eins gibt) hat nie aufgeladen. Lesefehler -> False (normale Vorwarnung)."""
        if self._free_ueur() is None or not founder_bonus.active():
            return False
        try:
            acc = self.wallet.account
            if acc is not None and billing_db.balance_ueur(acc) > 0:
                return False
            if acc is None:
                acc = freetier.room_account(self.wallet.room)
        except Exception:  # noqa: BLE001
            return False
        return founder_bonus.eligible(acc)

    def payload(self, left: float, *, bonus: bool = False) -> dict:
        free_u = self._free_ueur()
        bal = None
        if self.wallet.account is not None:
            with contextlib.suppress(Exception):
                bal = billing_pricing.ueur_to_eur(billing_db.balance_ueur(self.wallet.account))
        rate = self.burn_ueur_per_s()
        free_s = None
        if free_u is not None:
            free_s = 0 if free_u <= 0 else (int(free_u / rate) if rate else None)
        base = os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")
        free_only = free_u is not None and not bal  # Gratis-Teil ohne Guthaben dahinter
        bonus = bonus and free_only
        text = founder_bonus.announcement() if bonus else low_balance_announcement(free=free_only)
        return {
            "kind": "low_balance",
            "reason": "free" if free_only else "wallet",
            "bonus_pct": founder_bonus.pct() if bonus else None,
            "minutes_left": max(0, math.ceil(left / 60)),
            "seconds_left": max(0, int(left)),
            "free_s": free_s,
            "free_eur": None if free_u is None else round(free_u / billing_pricing.UEUR_PER_EUR, 2),
            "balance_eur": bal,
            "topup_url": f"{base}/aufladen",
            "text": text,
        }

    async def check(self) -> dict | None:
        """Einmal prüfen; liefert die Payload, wenn jetzt gewarnt werden muss."""
        if self.warned or self.wallet.exempt:  # Ausnahme (auch erst im Call gebunden): nie warnen
            return None
        left = await asyncio.to_thread(self.seconds_left)
        if left is None or left > max(self.warn_s, founder_bonus.WARN_SECONDS):
            return None
        # Gründer-Bonus: derselbe eine Hinweis kommt schon 2 Minuten vorher, mit dem Angebot
        bonus = await asyncio.to_thread(self.bonus_offer)
        if left > (max(self.warn_s, founder_bonus.WARN_SECONDS) if bonus else self.warn_s):
            return None
        self.warned = True
        return await asyncio.to_thread(lambda: self.payload(left, bonus=bonus))

    def start(self, guard: CallGuard, on_warn: Callable[[dict], Any]) -> None:
        async def _run() -> None:
            while not guard.ended and not self.warned:
                await asyncio.sleep(free_tick_seconds())
                if guard.ended:
                    return
                try:
                    p = await self.check()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[low-balance] check failed: %r", e)
                    continue
                if p is not None:
                    logger.info("[low-balance] room=%s %s", self.wallet.room, json.dumps(p))
                    await on_warn(p)

        self._task = asyncio.create_task(_run())


def low_balance_warn_seconds() -> float:
    return _positive_env_seconds("VH_LOW_BALANCE_WARN_SECONDS", DEFAULT_LOW_BALANCE_WARN_SECONDS)


DEFAULT_LANG = call_lang.DEFAULT


def room_lang(room: Any) -> str:
    """Call-Sprache aus den LiveKit-Raum-Metadaten ({"vh.lang": "en"}), sonst Deutsch."""
    return call_lang.from_room_metadata(getattr(room, "metadata", "") or "")


AGENT_COMING_DE = "Dein Agent kommt gleich dazu."
AGENT_COMING_EN = "Your agent is joining in a moment."


def is_agent_call_room(room: Any) -> bool:
    """Raum aus MCP create_call (agent_call.py): Metadaten {"vh.ac": 1} beim CreateRoom."""
    try:
        data = json.loads(getattr(room, "metadata", "") or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("vh.ac"))


# Solo (Produktentscheidung 18.10.): Delta meldet sich NUR als er selbst (eigene Stimme, "Delta"), solange
# KEIN Agent im Call ist. Tritt ein Agent bei, bricht eine noch laufende eigene Ansage ab
# (Gruß, "Dein Agent kommt gleich dazu"); ab dann spricht alles mit Stimme und Ich-Form des
# Agenten (solo.py). Ohne Solo unverändert.
def solo_cut_on_agent(room: Any, handle: Any) -> None:
    """Solo: eigene Ansage `handle` abbrechen, sobald ein Agent beitritt (einmalig)."""
    if handle is None or not solo_mode.is_solo():
        return
    st = {"done": False}

    def _joined(p: Any) -> None:
        if st["done"] or not is_visible_operator(p):
            return
        st["done"] = True
        if getattr(handle, "done", lambda: False)():
            return
        with contextlib.suppress(Exception):
            handle.interrupt()
        logger.info("[solo] eigene Ansage abgebrochen, Agent ist da")

    room.on("participant_connected", _joined)


def wire_agent_coming(session: Any, room: Any, *, live: bool) -> None:
    """Agent-Call: Der Mensch hat den Link geöffnet, der Agent ist noch nicht da. Delta sagt
    EINMAL "Dein Agent kommt gleich dazu", sobald ein Mensch im Raum ist und solange kein
    Operator da ist (Befund 09.10.: Inhaber saß allein mit Delta). Über speak_notice, den
    bestehenden Weg für kurze Systemansagen. Solo: erst nach GREETING_DELAY_S und nur, wenn
    auch ListParticipants keinen beitretenden Agenten kennt (_operator_listed, wie der Gruß)."""
    if not is_agent_call_room(room):
        return
    done: dict[str, Any] = {"said": False, "task": None}

    def _human() -> bool:
        return any(is_human(p) for p in room.remote_participants.values())

    def _say() -> None:
        done["said"] = True
        handle = speak_notice(session, AGENT_COMING_EN if call_lang.is_en() else AGENT_COMING_DE, live=live)
        solo_cut_on_agent(room, handle)

    async def _later() -> None:
        await asyncio.sleep(GREETING_DELAY_S)
        if done["said"] or operator_agent_present(room) or not _human():
            done["task"] = None
            return
        if await asyncio.to_thread(_operator_listed, room):  # Agent tritt gerade bei
            done["said"] = True
            return
        if not done["said"] and not operator_agent_present(room):
            _say()

    def _maybe(*_: Any) -> None:
        if done["said"] or operator_agent_present(room) or not _human():
            return
        if solo_mode.is_solo():
            if done["task"] is None:
                done["task"] = asyncio.get_running_loop().create_task(_later())
            return
        _say()

    room.on("participant_connected", _maybe)
    _maybe()


# Begrüßung (Produktentscheidung 10.10.): Delta sagt EINMAL je Call einen kurzen Gruß in der
# Call-Sprache, ca. GREETING_DELAY_S nach dem Verbinden des Menschen. Live (#290): "Wie kann
# ich helfen?"; Normal (Decision Board 10.10., vorher schwieg Delta bis zur ersten Äußerung):
# Hinweis, die eigene KI hinzuzufügen. Nicht im Agent-Call-Raum (dort "Dein Agent kommt
# gleich dazu"), nicht im Review-Raum (der Agent tritt gleich bei), nicht mit Operator-Agent
# im Raum, nicht wenn schon jemand spricht und nicht nach einem Neustart in einen laufenden
# Call (Raum älter als GREETING_FRESH_S). Über speak_notice (Normal: TTS-say, Live:
# wörtliche Anweisung).
LIVE_GREETING_DE = "Hallo, ich bin Delta. Wie kann ich helfen?"
LIVE_GREETING_EN = "Hi, I'm Delta. How can I help?"
NORMAL_GREETING_DE = "Hallo, ich bin Delta. Füg deine KI hinzu, dann kann ich dir helfen."
NORMAL_GREETING_EN = "Hi, I'm Delta. Add your AI and I can help you."
GREETING_DELAY_S = 1.0
GREETING_FRESH_S = 60.0


def _room_age_s(room: Any) -> float:
    """Sekunden seit dem Anlegen des Raums; unbekannt -> 0 (frisch)."""
    try:
        created = room.creation_time.timestamp()
    except Exception:  # noqa: BLE001
        return 0.0
    return max(0.0, time.time() - created) if created > 0 else 0.0


def _room_created_iso(room: Any) -> str:
    """Anlegezeit des LiveKit-Raums (UTC-ISO wie call_ledger.started_at); unbekannt -> ''.
    Grenze "derselbe Call" für die Kostenanzeige über einen Handover (ledger.call_billed_before)."""
    try:
        created = room.creation_time.timestamp()
    except Exception:  # noqa: BLE001
        return ""
    if not (isinstance(created, (int, float)) and created > 0):
        return ""
    return datetime.fromtimestamp(created, UTC).isoformat()


def greeting_text(live: bool) -> str:
    if live:
        return LIVE_GREETING_EN if call_lang.is_en() else LIVE_GREETING_DE
    return NORMAL_GREETING_EN if call_lang.is_en() else NORMAL_GREETING_DE


def _operator_listed(room: Any) -> bool:
    """Steht ein Operator-Agent schon in der LiveKit-Teilnehmerliste (auch noch beim Beitreten)?
    Live-Test 10.10.: Agent trat 0,7 s nach dem Menschen bei, der Worker sah ihn aber erst
    2,7 s nach seinem eigenen Start (Teilnehmer-Update verzögert), der Gruß kam trotzdem.
    ListParticipants (Box-lokal) kennt ihn sofort. Fehler -> False (dann nur der lokale Blick)."""
    name = getattr(room, "name", "") or ""
    if not name:
        return False
    try:
        from .redispatch import _lk_participants  # noqa: PLC0415

        return any((p.get("attributes") or {}).get("vh.role") == "agent" for p in _lk_participants(name))
    except Exception:  # noqa: BLE001
        return False


def wire_greeting(session: Any, room: Any, *, live: bool, review: bool = False) -> None:
    if review or is_agent_call_room(room) or _room_age_s(room) > GREETING_FRESH_S:
        return
    state: dict[str, Any] = {"done": False, "task": None}

    def _human() -> bool:
        return any(is_human(p) for p in room.remote_participants.values())

    def _busy() -> bool:
        return (operator_agent_present(room)
                or getattr(session, "user_state", None) == "speaking"
                or getattr(session, "agent_state", None) == "speaking")

    async def _later() -> None:
        await asyncio.sleep(GREETING_DELAY_S)
        if state["done"] or _busy() or not _human():
            return
        if await asyncio.to_thread(_operator_listed, room):  # Agent tritt gerade bei
            state["done"] = True
            return
        if state["done"] or _busy():
            return
        state["done"] = True
        solo_cut_on_agent(room, speak_notice(session, greeting_text(live), live=live))

    def _maybe(*_: Any) -> None:
        if state["done"] or state["task"] is not None or not _human():
            return
        state["task"] = asyncio.get_running_loop().create_task(_later())

    room.on("participant_connected", _maybe)
    _maybe()


def phone_opening_say(session: Any, text: str, *, live: bool) -> object:
    """Eröffnung am Telefon: nicht unterbrechbar (FlowDesk-Vorbild: sonst kappt schon das erste
    "Hallo?" des Menschen den Satz). Live: [System]-Turn wie live_say, aber ohne Unterbrechung."""
    logger.info("[phone-opening]%s say len=%d", " (live)" if live else "", len(text or ""))
    try:
        if live:
            from .live import live_notice_user_input  # noqa: PLC0415
            from .relay import register_live_notice  # noqa: PLC0415

            handle = session.generate_reply(user_input=live_notice_user_input(text), allow_interruptions=False)
            register_live_notice(session, handle, text)
            return handle
        return session.say(text, allow_interruptions=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("[phone-opening] say fehlgeschlagen: %s", type(e).__name__)
        return None


def wire_phone_opening(session: Any, room: Any, *, live: bool, review: bool = False) -> None:
    """call_me-Telefon (Live 27.10., bold-pulse-onyx-YD5F): Das Telefon klingelte, Delta schwieg
    über den Grund. Sobald der SIP-Teilnehmer abgehoben hat (sip.callStatus == active; schon beim
    Wählen ist er im Raum), sagt Delta EINMAL fest, wer anruft und warum (delta_turn.
    phone_opening_text aus vh.call_message / vh.call_reason / vh.call_from). Unabhängig von
    wire_greeting (60-s-Sperre, Agent im Raum). Aufgelegt: beim nächsten Abheben wieder einmal.
    Geloggt werden nur Metadaten."""
    if review:
        return
    from .delta_turn import SIP_ACTIVE, SIP_STATUS_ATTR, phone_opening_text  # noqa: PLC0415
    from .participants import human_name  # noqa: PLC0415

    done: set[str] = set()

    def _check(*_a: Any) -> None:
        for p in list((getattr(room, "remote_participants", None) or {}).values()):
            ident = getattr(p, "identity", "") or ""
            attrs = dict(getattr(p, "attributes", None) or {})
            if (not _is_phone_leg(p) or ident in done
                    or str(attrs.get(SIP_STATUS_ATTR) or "") != SIP_ACTIVE):
                continue
            done.add(ident)
            name = human_name(p)
            if name and sum(c.isdigit() for c in name) >= 3:
                name = None   # nie eine Nummer als Name
            text = phone_opening_text(attrs, name, en=call_lang.is_en())
            logger.info("[phone-opening] abgehoben: message=%s reason=%s from=%s name=%s",
                        bool(attrs.get("vh.call_message")), bool(attrs.get("vh.call_reason")),
                        bool(attrs.get("vh.call_from")), bool(name))
            phone_opening_say(session, text, live=live)

    def _gone(p: Any) -> None:
        done.discard(getattr(p, "identity", "") or "")

    room.on("participant_connected", _check)
    room.on("participant_attributes_changed", _check)
    room.on("participant_disconnected", _gone)
    _check()


# Beitritts-Ansage (P0, Produktentscheidung 10.10., Raum 89WL): trat ein Agent bei und sagte nichts
# (quiet:true, kein say), saß der Mensch im Stillen und dachte, nichts geht. Jetzt sagt Delta
# beim Beitritt eines Agenten IMMER "<Label> ist jetzt im Call und hört zu.", unabhängig vom
# Agenten und von quiet. Spricht der Agent selbst innerhalb von JOIN_ANNOUNCE_S (operator.say),
# entfällt die Ansage (kein doppelter Gruß). Mehrere Agenten im selben Fenster: eine Ansage.
# Je Identität höchstens einmal je Call (Bridge-Restore nach Deploy tritt mit derselben
# Identität neu bei). Nur mit Mensch im Raum; spricht gerade jemand, kurz warten.
JOIN_ANNOUNCE_S = 3.0
JOIN_ANNOUNCE_WAIT_S = 6.0   # höchstens so lange zusätzlich warten, solange jemand spricht


def join_announce_text(names: list[str]) -> str:
    """Agenten beim Namen, ohne Namen "Ein Agent"; nie ein Wort aus dem Stimmengeschlecht
    (Produktentscheidung 05.11.2026)."""
    en = call_lang.is_en()
    # Solo: Delta IST der Agent (eine Stimme, Ich-Form, Bug 18.10.). is_solo statt
    # first_person: die Ansage gilt einem beigetretenen Agenten, auch wenn die Anwesenheit
    # (relay.on_agent_presence, eigener Task) noch nicht nachgezogen ist.
    if solo_mode.is_solo():
        return "I'm in the call now and listening." if en else "Ich bin jetzt im Call und höre zu."
    names = [n for n in names if n] or (["An agent"] if en else ["Ein Agent"])
    if len(names) == 1:
        who = names[0]
    else:
        who = ", ".join(names[:-1]) + (" and " if en else " und ") + names[-1]
    if en:
        return f"{who} {'is' if len(names) == 1 else 'are'} in the call now and listening."
    return f"{who} {'ist' if len(names) == 1 else 'sind'} jetzt im Call und {'hört' if len(names) == 1 else 'hören'} zu."


def solo_at_start(metadata: object) -> bool:
    """Ein-Agent-Modus beim Job-Start aus den Raum-Metadaten (vh.solo, ohne Schlüssel der
    Server-Default), Normal UND Live (Befund 20.10.: Live-Solo sprach in der dritten Person)."""
    return solo_mode.set_current(solo_mode.from_room_metadata(metadata))


def solo_metadata_changed(metadata: object, *, live: bool, present: bool) -> bool:
    """room_metadata_changed (Bug 18.10.): vh.solo im laufenden Call nachgetragen/geändert ->
    Modus und Anwesenheit setzen; True = geändert (Stimme, Prompt nachziehen). Ohne Schlüssel
    oder unverändert: nichts. Gilt auch im Live-Modus (Befund 20.10.); `live` bleibt für
    Aufrufer, die Live anders nachziehen (worker._solo_meta)."""
    del live
    flag = solo_mode.flag_from_metadata(metadata)
    if flag is None or flag == solo_mode.is_solo():
        return False
    solo_mode.set_current(flag)
    solo_mode.set_present(present)
    return True


# SpeechHandle-id -> Agent, in dessen Stimme Delta einen eigenen Satz spricht (Join-Ansage im
# Solo): Transkript "<Agent> (Delta)" (Produktentscheidung 28.10.). Nur die letzten VOICED_FOR_MAX.
VOICED_FOR: dict[str, str] = {}
VOICED_FOR_MAX = 50


def _announce_in_own_voice(session: Any, voices: Any, ident: str, text: str) -> bool:
    """Solo mit mehreren Agenten (Produktentscheidung 20.10.): Ansage eines weiteren Agenten (nicht Lead) in
    SEINER Stimme (opvoice), sonst klänge sie wie der erste Agent. True = gesprochen."""
    if voices is None or not solo_mode.is_solo() or ident == getattr(voices, "lead", None):
        return False
    if voices.voice_for(ident) is None:
        return False
    try:
        h = session.say(text, audio=voices.audio_for(ident, text), allow_interruptions=True)
    except Exception as e:  # noqa: BLE001  ohne eigene Stimme: wie bisher über die Session
        logger.warning("[join-announce] own voice: %s", type(e).__name__)
        return False
    hid = str(getattr(h, "id", "") or "")
    if hid:
        VOICED_FOR[hid] = ident
        for old in list(VOICED_FOR)[:-VOICED_FOR_MAX]:
            VOICED_FOR.pop(old, None)
    return True


# Räume, in denen der Session Watcher schon vorgestellt wurde (einmal je Call, nicht bei Rückkehr)
WATCHER_INTRODUCED: dict[str, bool] = {}
WATCHER_INTRODUCED_MAX = 500


def wire_join_announce(session: Any, room: Any, *, live: bool, voices: Any = None) -> None:
    from .participants import is_session_watcher, operator_spoken_name, watcher_intro_text

    st: dict[str, Any] = {"pending": {}, "said": set(), "done": set(), "task": None, "w_task": None}

    async def _watcher_later() -> None:
        try:
            await asyncio.sleep(JOIN_ANNOUNCE_S)
            waited = 0.0
            while _speaking() and waited < JOIN_ANNOUNCE_WAIT_S:
                await asyncio.sleep(0.5)
                waited += 0.5
        except asyncio.CancelledError:
            st["w_task"] = None
            raise
        st["w_task"] = None
        key = str(getattr(room, "name", "") or "")
        if WATCHER_INTRODUCED.get(key) or not _human():
            return
        WATCHER_INTRODUCED[key] = True
        while len(WATCHER_INTRODUCED) > WATCHER_INTRODUCED_MAX:
            WATCHER_INTRODUCED.pop(next(iter(WATCHER_INTRODUCED)))
        logger.info("[join-announce] session watcher intro, live=%s", live)
        speak_notice(session, watcher_intro_text(), live=live)

    def _watcher_joined(p: Any) -> None:
        if WATCHER_INTRODUCED.get(str(getattr(room, "name", "") or "")) or st["w_task"] is not None:
            return
        with contextlib.suppress(RuntimeError):
            st["w_task"] = asyncio.get_running_loop().create_task(_watcher_later())

    def _human() -> bool:
        return any(is_human(p) for p in room.remote_participants.values())

    def _speaking() -> bool:
        return (getattr(session, "user_state", None) == "speaking"
                or getattr(session, "agent_state", None) == "speaking")

    def _schedule() -> None:
        try:
            st["task"] = asyncio.get_running_loop().create_task(_later())
        except RuntimeError:   # keine laufende Loop (Worker endet): nichts mehr ansagen
            st["task"] = None

    async def _later() -> None:
        try:
            await asyncio.sleep(JOIN_ANNOUNCE_S)
            waited = 0.0
            while _speaking() and waited < JOIN_ANNOUNCE_WAIT_S:
                await asyncio.sleep(0.5)
                waited += 0.5
        except asyncio.CancelledError:
            st["task"] = None
            raise
        batch, st["pending"] = st["pending"], {}
        st["task"] = None
        idents = [ident for ident in batch if ident not in st["said"] and ident in room.remote_participants]
        st["done"].update(batch)
        if not idents or not _human():
            return
        if not live:  # Solo: jeder weitere Agent sagt es selbst, in seiner Stimme
            idents = [i for i in idents
                      if not _announce_in_own_voice(session, voices, i, join_announce_text([batch[i]]))]
        names = [batch[i] for i in idents]
        if names:
            logger.info("[join-announce] %d agent(s), live=%s", len(names), live)
            speak_notice(session, join_announce_text(names), live=live)

    def _joined(p: Any) -> None:
        if is_session_watcher(p):   # eigene, einmalige Vorstellung statt "<Name> ist jetzt im Call"
            _watcher_joined(p)
            return
        if not is_visible_operator(p) or p.identity in st["done"] or p.identity in st["pending"]:
            return
        st["pending"][p.identity] = operator_spoken_name(p) or ""
        if st["task"] is None:
            _schedule()

    def _data(pkt: Any) -> None:
        p = getattr(pkt, "participant", None)
        if getattr(pkt, "topic", "") == "operator.say" and p is not None and is_operator_agent(p):
            st["said"].add(p.identity)   # Agent spricht selbst: keine Ansage für ihn

    room.on("participant_connected", _joined)
    room.on("data_received", _data)
    # Worker startet erst nach dem Agenten (Operator-Join dispatcht Delta): frischer Raum ->
    # die schon anwesenden Agenten ebenfalls ansagen; nach einem Neustart in einen laufenden
    # Call (Raum älter als GREETING_FRESH_S) nicht.
    if _room_age_s(room) <= GREETING_FRESH_S:
        for p in list(room.remote_participants.values()):
            _joined(p)


def is_live() -> bool:
    """Gemini-Live-Testworker (eigener Dienst voice-ai-live), sonst klassisch."""
    return os.environ.get("VOICEHOOK_PIPELINE", "pipeline").strip().lower() == "live"


def live_uses_pipeline() -> bool:
    """Live-Worker fährt statt Gemini Live die Normal-Kette (Deepgram, Gemini-Text, Chirp3-HD)
    plus v5-Kontext-Graph (Produktentscheidung 05.11.: "live einfach v5 stack"). VOICEHOOK_LIVE_PIPELINE=v5
    schaltet ein, alles andere aus (Standard aus). Wirkt nur im Live-Worker (is_live). Englische
    Räume genauso (Produktentscheidung 05.11.: "wieso englische anders? kann doch genauso"): v5graph wählt Regeln,
    Startgraph und Graph-Schreiber nach call_lang, Hören und Sprechen laufen wie Normal über die
    Call-Sprache."""
    return is_live() and os.environ.get("VOICEHOOK_LIVE_PIPELINE", "").strip().lower() == "v5"


def normal_uses_v5() -> bool:
    """Normal-Worker bekommt den v5-Kontext-Graph (Produktentscheidung 05.11.: "normal wird live mit v5 stack
    auf api"; Normal-Kette bleibt, Denkmodell VOICEHOOK_LLM_MODEL). VOICEHOOK_NORMAL_PIPELINE=v5
    schaltet ein, alles andere aus (Standard aus). Wirkt nur im Normal-Worker; englische Räume
    genauso wie bei live_uses_pipeline."""
    return not is_live() and os.environ.get("VOICEHOOK_NORMAL_PIPELINE", "").strip().lower() == "v5"


DEFAULT_LIVE_V5_LLM_MODEL = "gemini-3.5-flash-lite"


def live_v5_llm_model() -> str:
    """Denk-Modell im v5-Weg: VOICEHOOK_LIVE_V5_LLM_MODEL, Standard gemini-3.5-flash-lite
    (Denken minimal über llm.thinking_kwargs)."""
    return (os.environ.get("VOICEHOOK_LIVE_V5_LLM_MODEL") or DEFAULT_LIVE_V5_LLM_MODEL).strip()


def price_mode(mode: str) -> str:
    """Preisfaktor-Modus (billing/pricing.factor): Live mit v5-Kette wird wie Normal berechnet
    (Faktor 3, Produktentscheidung 05.11. "ja, 3"); Raum-Routing und Ledger-Modus bleiben "live"."""
    return "normal" if mode == "live" and live_uses_pipeline() else mode


def fix_transcript_event(ev: Any, fix: Callable[[str], str]) -> None:
    """user_input_transcribed (Live): Korrektur-Liste auf ev.transcript anwenden, in place,
    bevor Adressierung, Browser und Agenten es lesen. Nicht setzbar -> unverändert."""
    text = getattr(ev, "transcript", None)
    if isinstance(text, str) and text:
        with contextlib.suppress(Exception):
            ev.transcript = fix(text)


def build_session(live_voice: str | None = None, keyterm: list[str] | None = None) -> KeepAliveSession:
    """live_voice: im Live-Modus die gewählte Gemini-Stimme (Job-Metadaten), sonst
    Server-Stimme. Im Normalmodus ohne Wirkung. keyterm: Vokabular des Kontos für
    Deepgram nova-3 (nur Normal; Live bekommt es über die System-Instruktion).
    KeepAliveSession (llmguard.py): ein LLM-Fehler schließt die Session nie (Prod 20.10.:
    Gemini 402 beendete den Call)."""
    install_no_speaking_rate()
    if is_live() and not live_uses_pipeline():
        from . import live

        # Lokale VAD (Silero) neben Geminis Server-VAD (Produktentscheidung 06.10.2026, "Agents reden mir
        # rein"): Gemini meldet Sprechbeginn erst mit der Input-Transkription (E2E main: 4,9
        # bis 9,2 s nach Sprechbeginn) und user_state "listening" erst nach Deltas Antwort.
        # Mit eigener VAD treibt livekit user_state und _user_silence_event (generate_reply
        # wartet darauf) in Echtzeit; Turn-Erkennung und Barge-in bleiben bei Gemini.
        vad = live.build_live_vad()
        if vad is not None:
            return KeepAliveSession(llm=live.build_live_llm(voice=live_voice), vad=vad)
        return KeepAliveSession(llm=live.build_live_llm(voice=live_voice))
    from . import deltastream  # noqa: PLC0415

    stream = deltastream.enabled()
    if stream:
        # Delta-Strom (Produktentscheidung 28.10., Karte #21): kein Satzende-Detektor, keine Notbremse, kein
        # Geräusch-Turn-Gate; livekit "manual", der Worker committet je Update (DeltaStream),
        # Barge-in weiter über die VAD (deltastream.install)
        deltastream.install()
    else:
        install_capped_dynamic_endpointing()
        from . import noiseturn  # noqa: PLC0415  Klopfen/Knacken bricht keine Ausgabe ab (28.10.)

        noiseturn.install()
    from . import bargeword  # noqa: PLC0415  Barge-in nur mit echtem Wort, beide Pfade (29.10.)

    bargeword.install()
    # Marken ([emo:..], nackt "[neutral]") nie sprechen, egal über welchen Pfad (visual.py);
    # livekit-Defaults (Markdown, Emoji) bleiben dahinter; zuletzt die Aussprache-Tabelle nur
    # für die TTS (pronounce.py), gilt auch für opvoice.
    # Live-Worker mit v5-Kette: eigenes Denk-Modell, sonst alles wie Normal
    llm = build_llm(model=live_v5_llm_model()) if is_live() else build_llm()
    return KeepAliveSession(stt=build_stt(**({"keyterm": keyterm} if keyterm else {})), tts=session_tts(build_tts()), llm=llm,
                        tts_text_transforms=tts_transforms(),
                        turn_handling={"preemptive_generation": {"enabled": preemptive_generation()},
                                       "turn_detection": "manual" if stream else build_turn_detector(),
                                       # Strom: keine Wartezeit nach dem Commit (Delta entscheidet)
                                       "endpointing": ({**endpointing_options(), "mode": "fixed", "min_delay": 0.0}
                                                       if stream else endpointing_options()),
                                       "interruption": interruption_options()})


POWER_STATE_RESEND_S = (0.0, 2.0, 4.0)


def _install_power(ctx: Any, *, session: Any, agent: Any, rt: bool, wallet: Any, free: Any,
                   kb_live: Any, book: Callable[[Any], None], keyterm: list[str] | None = None) -> Any:
    """Power-Modus im laufenden Call (power.py): delta.mode vom Konto-Inhaber, delta.mode_state an die
    Menschen (bei jeder Änderung und beim Beitritt), Modelltausch über Agent.update_options, Preisfaktor
    "power" und Gateway-Stundensatz nur solange Power an ist. Nur mit VOICEHOOK_POWER=1 aufgerufen."""
    from . import kanban_account

    swap = _power.ModelSwap(agent, session)
    clock = _power.CostClock(book)
    base_price = {"wallet": getattr(wallet, "price_mode", "normal"), "free": getattr(free, "price_mode", "normal")}
    vad_box: list = []

    def _account() -> str | None:
        return kanban_account.account_for_room(ctx.room.name)

    async def _settings() -> _power.Settings:
        from . import account_power

        acc = await asyncio.to_thread(_account)
        # gebuchte Karte (power_gpu) des Konto-Inhabers vor Konto/Env; DB-Lesen nicht in der Loop
        s = await asyncio.to_thread(lambda: _power.merged_settings(account_power.load(acc) if acc else None,
                                                                    account_id=acc))
        if not vad_box and s.has_gateway:   # VAD für den StreamAdapter der Gateway-STT, nicht in der Loop laden
            from .gate import load_vad

            vad_box.append(await asyncio.to_thread(load_vad))
        return s

    def _build(s: _power.Settings) -> dict:
        return _power.build_models(
            s, fallback_llm=None if s.private_mode else (build_llm(model=live_v5_llm_model()) if is_live()
                                                           else build_llm()),
            fallback_stt=build_stt(**({"keyterm": keyterm} if keyterm else {}))
            if s.has_gateway and not s.private_mode else None,
            fallback_tts=build_tts() if s.has_gateway and not s.private_mode else None,
            vad=vad_box[0] if vad_box else None, on_error=lambda part: sw.runtime_failure(part))

    def _say(text: str) -> None:
        session.say(text, allow_interruptions=True)

    async def _publish(body: dict, dest: list[str] | None = None) -> None:
        ids = dest if dest is not None else human_identities(ctx.room)
        if ids:
            await ctx.room.local_participant.publish_data(
                payload=json.dumps(body).encode(), topic=_power.TOPIC_STATE, reliable=True,
                destination_identities=ids)

    from . import websearch as _ws

    ws_tool = _ws.make_tool()

    def _ws_bind(on: bool) -> None:
        """web_search nur solange Power an ist (websearch.py); Live bleibt unverändert."""
        if ws_tool is None:
            return
        cur = [t for t in list(getattr(agent, "tools", []) or []) if t is not ws_tool]
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(agent.update_tools([*cur, ws_tool] if on else cur))

    gpu_beat: list[asyncio.Task] = []

    async def _gpu_heartbeat() -> None:
        """Gebuchte Karte in Nutzung (power_gpu Leerlauf-Stopp im HTTP-Prozess sieht das über die DB)."""
        from . import power_gpu

        while True:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(power_gpu.mark_use, ctx.room.name, True)
            await asyncio.sleep(60)

    def _gpu_use(on: bool) -> None:
        from . import power_gpu

        while gpu_beat:
            gpu_beat.pop().cancel()
        if on:
            with contextlib.suppress(RuntimeError):
                gpu_beat.append(asyncio.get_running_loop().create_task(_gpu_heartbeat()))
        elif power_gpu.enabled():
            with contextlib.suppress(Exception):
                power_gpu.mark_use(ctx.room.name, False)

    def _on_mode(mode: str, s: _power.Settings | None) -> None:
        on = mode == _power.MODE_POWER
        _ws_bind(on)
        _gpu_use(bool(on and s is not None and s.gpu_card))
        from . import bargeword as _bw

        _bw.set_vad_only(bool(on and s is not None and s.has_gateway))
        _power.set_gateway_stt(bool(on and s is not None and s.has_gateway))
        if on:
            wallet.price_mode = free.price_mode = "power"
            clock.start((s.cost_usd_per_h if s else None) or 0.0)
        else:
            clock.stop()   # erst die Power-Zeit zum Power-Faktor buchen, dann umschalten
            wallet.price_mode, free.price_mode = base_price["wallet"], base_price["free"]
        # Private Mode: STT-/TTS-Fehler der Power-Teile schließen die Session nie (kein Cloud-Rückfall,
        # die Seite entscheidet über "live"), llmguard.KeepAliveSession
        session.power_private_active = bool(on and s is not None and s.private_mode)
        _power.set_private(session.power_private_active)
        logger.info("[power] room=%s price_mode=%s", ctx.room.name, wallet.price_mode)

    sw = _power.PowerSwitch(settings=_settings, build=_build, apply=swap, say=_say, publish=_publish,
                            on_mode=_on_mode, can_swap=not rt)

    def _is_owner(p: Any) -> bool:
        if kb_live is not None:
            return getattr(p, "identity", None) in kb_live.owners()
        return _power.is_owner(p, _account(), is_human)

    def _on_packet(pkt: Any) -> None:
        if getattr(pkt, "topic", "") != _power.TOPIC_MODE:
            return
        p = getattr(pkt, "participant", None)
        if not _is_owner(p):
            logger.info("[power] delta.mode ignoriert (nicht Inhaber)")
            return
        req = _power.parse_packet(pkt.data)
        from . import own_voice  # noqa: PLC0415

        if own_voice.known(req.get("voice")) and not own_voice.is_own(req.get("voice"), _account()):
            logger.info("[power] eigene stimme gehoert nicht diesem konto bzw. ist aus")   # nie fremde Stimme
            req.pop("voice")
        opts = {k: v for k, v in req.items() if k != "mode"}
        if opts:
            asyncio.create_task(sw.set_options(opts))
        if "mode" in req:
            asyncio.create_task(sw.request(req["mode"]))

    async def _announce_state(ident: str) -> None:
        # Seite kann das erste Paket verpassen (Datenkanal noch nicht offen): Knopf erschien erst nach
        # Neuladen (Produktentscheidung 05.11.). Darum sofort, nach 2 s und nach 6 s; die Seite ersetzt den Stand.
        for delay in POWER_STATE_RESEND_S:
            if delay:
                await asyncio.sleep(delay)
            with contextlib.suppress(Exception):
                await _publish(sw.snapshot(), [ident])

    def _joined(p: Any) -> None:
        if is_human(p):
            asyncio.create_task(_announce_state(p.identity))

    ctx.room.on("data_received", _on_packet)
    ctx.room.on("participant_connected", _joined)
    if getattr(ctx, "add_shutdown_callback", None) is not None:
        async def _stop_clock(*_a: Any) -> None:
            clock.stop()
            _gpu_use(False)

        ctx.add_shutdown_callback(_stop_clock)
    for p in list(ctx.room.remote_participants.values()):
        _joined(p)
    return sw


def tts_transforms() -> list:
    """Marken ([emo:..], nackt "[neutral]") nie sprechen (visual.py), Satzende-Leerzeichen
    (ttsflush.py, nur mit Feature: livekits filter_markdown hält ein Satzzeichen am Chunk-Ende
    sonst bis zum nächsten Chunk zurück), livekit-Defaults (Markdown, Emoji), zuletzt die
    Aussprache-Tabelle nur für die TTS (pronounce.py)."""
    from . import ordinal_speech, ttsflush

    spacer = [ttsflush.sentence_spacer] if ttsflush.enabled() else []
    # Ordnungszahlen als Wort (Produktentscheidung 10.11., fest, nie entfernen: test_ordinal_speech prüft das)
    return [tts_tag_filter, *spacer, "filter_markdown", "filter_emoji", ordinal_speech.tts_transform,
            tts_transform]


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def interruption_options() -> dict:
    """Barge-in im Normal-Modus (Produktentscheidung 21.10., Hintergrundstimmen): livekit pausiert die
    Ausgabe per VAD erst ab VOICEHOOK_BARGE_MIN_S zusammenhängender Sprache (statt 0,5 s).
    min_words bleibt livekit-Default 0: livekits Wortgrenze verwirft zu kurze Nutzer-Turns
    ganz (agent_activity.on_end_of_turn), ein "Stopp" käme nie an. Wörter, Füllwörter, Echo
    und fremde Sprecher wertet die Relay (relay.barge_verdict); Stoppwörter schneiden sofort."""
    from .relay import barge_min_s

    return {"min_duration": barge_min_s()}


def endpointing_options() -> dict:
    """Satzende. Default "semantic" (Produktentscheidung 22.10., Decision Board #7 "bitte satzende
    erkennung only", eotsemantic.py): min 0, der Satzende-Detektor entscheidet allein, max
    3 s nur als Notbremse; livekit sieht "fixed", die Logik steckt im Endpointing aus
    install_capped_dynamic_endpointing. Alter Stand (17.10.): VOICEHOOK_EOT_MODE=dynamic,
    min 0,5 s, max 4 s (dynamic lernt die Pausen, EMA). Env: VOICEHOOK_EOT_MODE,
    VOICEHOOK_EOT_MIN_S, VOICEHOOK_EOT_MAX_S."""
    from . import eotsemantic

    if eotsemantic.semantic_on():
        hi = max(0.0, _env_float("VOICEHOOK_EOT_MAX_S", eotsemantic.SEMANTIC_MAX_S))
        return {"mode": "fixed", "min_delay": 0.0, "max_delay": hi}
    mode = eotsemantic.mode()
    lo = max(0.0, _env_float("VOICEHOOK_EOT_MIN_S", 0.5))
    return {"mode": mode, "min_delay": lo, "max_delay": max(lo, _env_float("VOICEHOOK_EOT_MAX_S", 4.0))}


class _NoSpeakingRateStream:
    """Ersatz für livekits SpeakingRateStream: nimmt Frames an, schätzt nichts, endet mit
    end_input/aclose. Gleiche Schnittstelle wie transcription/_speaking_rate.py (1.8.3)."""

    def __init__(self) -> None:
        self._done = asyncio.Event()

    def push_frame(self, frame: Any) -> None:
        pass

    def flush(self) -> None:
        pass

    def end_input(self) -> None:
        self._done.set()

    async def aclose(self) -> None:
        self._done.set()

    def __aiter__(self) -> _NoSpeakingRateStream:
        return self

    async def __anext__(self) -> Any:
        await self._done.wait()
        raise StopAsyncIteration


class NoSpeakingRateDetector:
    def stream(self) -> _NoSpeakingRateStream:
        return _NoSpeakingRateStream()


def install_no_speaking_rate() -> None:
    """Stimme brach mitten im Satz ab, Sekunden Stille (Produktentscheidung 20.10., Prod-Log: "event loop
    blocked" bis 1523 ms in transcription/_speaking_rate.py _stft). livekit-agents 1.8.3:
    RoomIO baut für jede Audio-Ausgabe einen TranscriptSynchronizer (room_io.py:177,
    sync_transcription nicht False), der je Segment SpeakingRateDetector().stream() anlegt
    (synchronizer.py:142/510). Dessen _main_task rechnet jeden 1-s-Fenster-Schritt (0,1 s)
    per Python-STFT direkt im Event-Loop, ohne await zwischen den Fenstern; die TTS liefert
    Audio schneller als Echtzeit, ein Satz staut so hunderte Fenster in einem Stück.
    Die Schätzung dient nur dem Tempo des lk.transcription-Texts, wenn die TTS keine
    Zeitstempel liefert (Chirp3-HD); die Seite liest lk.transcription nicht. Ohne sie taktet
    der Synchronizer nach Silben je Sekunde (STANDARD_SPEECH_RATE, am Segmentende aus
    Text/Audiodauer nachgeschätzt), synchronized_transcript (Mitschrift endet an der
    Abbruchstelle, #532) bleibt. AgentLiveText (#476) hängt am transcription_node davor und
    ist nicht betroffen. Eingehängt an der einzigen Erzeugungsstelle (Modul-Global im
    synchronizer), idempotent; Version ist gepinnt, test_speaking_rate prüft gegen die
    echte Library."""
    from livekit.agents.voice.transcription import synchronizer as sync

    if sync.SpeakingRateDetector is NoSpeakingRateDetector:
        return
    sync.SpeakingRateDetector = NoSpeakingRateDetector


def install_capped_dynamic_endpointing() -> None:
    """livekit-agents 1.8.3 "dynamic" lernt jede Pause zwischen zwei Nutzeräußerungen ohne
    Agentensprache dazwischen als Pause IM Satz, auch 15 s zwischen zwei Anliegen (Delta
    schweigt bei strict/Operator-Vorrang oft). Nach zwei solchen Lücken stand das gelernte
    Minimum bei 3,5 s statt 0,5 s und erholte sich kaum (alpha 0,9). Eine Pause länger als
    max_delay kann keine Pause im Satz sein (der Turn wäre dann schon zu): sie wird nicht
    gelernt. Eingehängt an der einzigen Erzeugungsstelle (agent_activity.create_endpointing),
    idempotent; Version ist gepinnt, test_worker prüft gegen die echte Library."""
    from livekit.agents.voice import agent_activity
    from livekit.agents.voice import endpointing as ep

    if getattr(agent_activity.create_endpointing, "_vh_capped", False):
        return

    class CappedDynamicEndpointing(ep.DynamicEndpointing):
        def on_end_of_speech(self, ended_at: float, *args, **kwargs) -> None:
            if self.between_utterance_delay > self.max_delay:
                self._utterance_ended_at = None  # neues Anliegen, keine Pause im Satz
            super().on_end_of_speech(ended_at, *args, **kwargs)

    orig = ep.create_endpointing

    def create(options):  # noqa: ANN001, ANN202
        from . import eotsemantic

        if eotsemantic.semantic_on() and options.get("mode") == "fixed":
            return eotsemantic.make_endpointing(options["min_delay"], options["max_delay"])
        if options.get("mode") == "dynamic":
            return CappedDynamicEndpointing(min_delay=options["min_delay"], max_delay=options["max_delay"],
                                            alpha=options["alpha"])
        return orig(options)

    create._vh_capped = True
    agent_activity.create_endpointing = create


def build_turn_detector():  # noqa: ANN201
    """livekit-Satzende-Modell (inference.TurnDetector, lokal turn-detector-v1-mini; lief
    vorher schon als Default mit). Deutsch-Schwelle "unwahrscheinliches Satzende" von 0,245
    auf 0,35 (VOICEHOOK_EOT_DE_THRESHOLD): Halbsätze warten öfter bis max statt min."""
    from livekit.agents import inference

    # die Schwelle ist bewusst gesetzt: livekits Warnung dazu nicht in jedem Call loggen
    lk = logging.getLogger("livekit.agents")
    quiet = logging.Filter()
    quiet.filter = lambda r: "non-default turn detection threshold" not in r.getMessage()
    lk.addFilter(quiet)
    from . import eotsemantic

    class _Detector(inference.TurnDetector):
        """Wie livekits Detektor; jeder Stream meldet seine Vorhersagen an eotsemantic.HINT
        (semantisches Satzende, eotp im [timing]-Log)."""

        def stream(self, *a, **kw):  # noqa: ANN002, ANN003, ANN202
            return eotsemantic.wrap_stream(super().stream(*a, **kw))

    try:
        return _Detector(unlikely_threshold={"de": _env_float("VOICEHOOK_EOT_DE_THRESHOLD", 0.35)})
    finally:
        lk.removeFilter(quiet)


def preemptive_generation() -> bool:
    """Vorab-Generierung (livekit preemptive_generation) im Normal-Modus, Default AUS.

    livekit-agents 1.8.3 startet sie per Default (enabled, max_retries 3) bei jedem finalen
    Transkript vor dem Turn-Ende. Prod-Logs 06.-09.10.2026 (green+blue, 611 Turns): nur
    ~70 ms (Median 28 ms) früher Ton, aber ~3,2 Gemini-Aufrufe je beantwortetem Turn
    (1226 für 387); verworfene Läufe, die schon ein Chunk hatten, melden LLMMetrics
    (cancelled) und werden gebucht, ohne gesprochen zu werden, und bei StopResponse-Turns
    (Stopp, Takt, strict) läuft die Vorab-Generierung ganz umsonst. Live nutzt sie nicht
    (RealtimeModel). VOICEHOOK_PREEMPTIVE_GENERATION=1 schaltet sie wieder ein.
    """
    return os.environ.get("VOICEHOOK_PREEMPTIVE_GENERATION", "0").strip().lower() in ("1", "true", "on", "yes")


async def entrypoint(ctx: JobContext) -> None:
    """Connect, start the mouthpiece session, bind operator.* handlers."""
    # Explicitly subscribe to participant audio so STT always has an input track.
    # Plain ctx.connect() leaves auto-subscribe to the lib default, which has
    # bitten us repeatedly: VAD ("speaking") still fires server-side but the
    # agent never receives the audio track → STT produces zero transcripts
    # (#55). AUDIO_ONLY is what an STT mouthpiece actually needs.
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    logger.info(
        "agent joined room=%s job=%s identity=%s",
        ctx.room.name,
        ctx.job.id,
        ctx.room.local_participant.identity,
    )
    from . import probe_room  # noqa: PLC0415

    if probe_room.is_probe_room(ctx.room.name):
        # Annahme-Probe des Deploys: beigetreten, das ist der Beleg. Nichts abrechnen, nichts sprechen, gehen.
        await probe_room.serve(ctx)
        return

    takeover = takeover_from_metadata(getattr(ctx.job, "metadata", ""))
    if takeover:
        logger.info("[handover] room=%s job=%s takes over from %s", ctx.room.name, ctx.job.id, takeover)
    other = other_voice_agent(ctx.room, takeover)
    if other:
        # Zweite Verteidigungslinie gegen Doppel-Dispatch (Vorfall 06.10.
        # cobalt-lumen-brisk-49JW: zwei Bots, jede Operator-Nachricht doppelt). Ein Delta
        # sitzt schon im Raum (auch ein draining Worker der alten Farbe): der NEUERE geht,
        # still, ohne call_end und ohne delete_room. LiveKit serialisiert Joins, also
        # sieht nur der später Beigetretene den anderen schon beim Connect.
        logger.warning("[duplicate] room=%s already has voice agent %s, job=%s leaves",
                       ctx.room.name, other, ctx.job.id)
        ctx.shutdown(reason="duplicate_voice_agent")
        return

    job_t0 = time.monotonic()  # Basis für `secs` im cost-Payload (ct/min nach Reload)
    live_mode = is_live()
    # Call-Sprache (lang.py): der Raum trägt sie in seinen Metadaten (server._ensure_room).
    # Normal und Live gleich (10.10.: Live sprach im EN-Raum fest Deutsch, weil hier DE
    # stand und Kern/Werksrolle beim Import gebaut wurden). Vor dem Bau der Session: STT,
    # TTS, Prompts, Live-Turns und feste Sätze lesen sie.
    call_lang.set_current(room_lang(ctx.room))
    if call_lang.current() != call_lang.DEFAULT:
        logger.info("[lang] room=%s lang=%s", ctx.room.name, call_lang.current())
    # Live mit v5-Kette (VOICEHOOK_LIVE_PIPELINE=v5): Medien-, Prompt- und Relay-Pfade wie Normal
    # (rt = Gemini-Realtime aus). Raum-Routing, Wallet-/Gratis-Modus und Ledger bleiben "live"
    # (live_mode), nur der Preisfaktor folgt Normal (price_mode). Schalter aus: rt == live_mode.
    v5 = (live_mode and live_uses_pipeline()) or (not live_mode and normal_uses_v5())
    rt = live_mode and not v5
    # v5-Verhalten je Job (v5mode): Delta spricht nur als Antwort auf den Menschen, kurzes Satzende
    _v5mode.set_active(v5)
    if v5:
        logger.info("[live-v5] room=%s Normal-Kette, llm=%s, worker=%s", ctx.room.name,
                    live_v5_llm_model() if live_mode else "VOICEHOOK_LLM_MODEL", "live" if live_mode else "normal")
    # Ein-Agent-Modus (solo.py): Raum-Metadaten vh.solo, ohne Schlüssel der Server-Default.
    # Normal und Live (Befund 20.10.: im Live-Solo fehlte die Ich-Form).
    solo_at_start(getattr(ctx.room, "metadata", "") or "")
    logger.info("[solo] room=%s solo=%s", ctx.room.name, solo_mode.is_solo())
    mode = "live" if live_mode else "normal"
    wallet = WalletCharger(ctx.room.name, mode)
    paid = wallet.lookup() is not None
    if wallet.refused:
        # Bindung beendet oder abgelaufen: der Raum läuft nie wieder auf Kosten des Kontos.
        logger.warning("[wallet] binding closed/expired, refusing room=%s", ctx.room.name)
        ctx.shutdown(reason="wallet_binding_closed")
        return
    # Gratis-Kontingent: Räume, die der HTTP-Server als Gratis-Raum angelegt hat
    # (host-call / live-room / invite-room). Hat der Raum zusätzlich ein Wallet, zahlt
    # es erst, wenn der Gratis-Teil aufgebraucht ist (Produktentscheidung 01.10.).
    free = FreeBudget(ctx.room.name, mode, wallet=wallet)
    free.lookup()
    if free.exempt or free.owner:
        wallet.exempt = True  # Owner/Operator: nie abbuchen, auch wenn ein Wallet am Raum hängt
    # Owner-/Admin-Live-Deckel (budget.py, seit 09.10. NUR diese Räume): Gratis-Live hängt
    # am Gratis-Topf, zahlende Kunden am Wallet; beide scheitern nie an diesem Deckel.
    owner_live = live_mode and (free.exempt or free.owner)
    if owner_live and budget.exhausted():
        logger.warning("[live-budget] owner/admin cap exhausted (%.2f USD), refusing room=%s",
                       budget.spent_usd(), ctx.room.name)
        ctx.shutdown(reason="live_budget_exhausted")
        return
    counted = free.load()
    if not counted and wallet.is_empty():
        # Raum gehört einem Wallet ohne Guthaben und hat keinen Gratis-Teil (mehr):
        # keine kostenpflichtige Session öffnen. Mit Gratis-Teil endet der Call erst,
        # wenn der aufgebraucht ist (FreeBudget).
        logger.warning("[wallet] empty, refusing room=%s", ctx.room.name)
        ctx.shutdown(reason="wallet_empty")
        return
    # Review-Demo-Raum (review_room.py): eigener Kostentopf mit Monats-/Tagesdeckel,
    # weder Wallet noch Gratis-Topf.
    from .review_room import ReviewBudget

    review = ReviewBudget(ctx.room.name)
    if not live_mode and not paid:
        review.load()
    if not paid and freetier.enabled(mode) and not free.known and not review.active:
        # fail-closed (Review 01.10. #2, Normal seit PR #93): Raum ohne Wallet und ohne
        # Gratis-Eintrag (z. B. neuer Slug über /api/token?invite=1, aufgeräumt, nie
        # über host-call/invite-room/live-room angelegt) läuft nicht unbegrenzt.
        logger.warning("[free] %s room=%s has neither wallet nor free entry, refusing", mode, ctx.room.name)
        ctx.shutdown(reason="free_room_unknown")
        return
    # Live: Stimme aus den Job-Metadaten (Wahl in der Oberfläche, vom Server geprüft);
    # gilt für die ganze Sitzung, ein laufender Call schaltet nie um.
    live_voice = None
    summarizer = None  # Normal: Verlaufs-Zusammenfasser, seine Kosten bucht _book_metric
    if rt:
        from .live_voices import voice_from_job_metadata

        live_voice = voice_from_job_metadata(getattr(ctx.job, "metadata", ""))
        logger.info("[live] room=%s voice=%s", ctx.room.name, live_voice or "server-default")
    # Eigenes Vokabular (vocab.py): Konto wie im Kosten-Ledger (Zahler, sonst angemeldeter
    # Ersteller), serverseitig aus der SQLite, nie aus Raum-Metadaten (die sehen alle).
    from . import vocab as vocab_mod

    # Stimmwahl (deltavoice.py, Bug 22.10.): delta.voice kann vor dem Handler unten ankommen
    # (Seite schickt beim Join des Workers) und verfiele; puffern, nach dem Handler nachspielen.
    # Registriert vor dem ersten await nach ctx.connect, davor läuft kein Ereignis.
    early_voice: list = []
    early_voice_done: list = [False]

    def _early_voice(packet) -> None:  # noqa: ANN001
        if not early_voice_done[0] and getattr(packet, "topic", None) == "delta.voice":
            early_voice.append(packet)

    ctx.room.on("data_received", _early_voice)
    room_vocab = await asyncio.to_thread(vocab_mod.for_room, wallet.account, free.account)
    vocab_fix = vocab_mod.Fixer(room_vocab.fixes, room_vocab.terms)
    # Aktuelle Korrektur-Liste; ein Operator kann im Call nachlegen (_vocab_reload, Topic vh.vocab)
    keyterm = [] if rt else vocab_mod.deepgram_keyterms(room_vocab)
    vocab_state: dict[str, Any] = {"fix": vocab_fix, "task": None, "again": False, "keyterm": keyterm}
    session = build_session(live_voice=live_voice, **({"keyterm": keyterm} if keyterm else {}))
    # TTS-Kanal jetzt aufbauen, nicht im ersten Satz (Prod 02.10.: 107 ms Loop-Blockade, verzerrt)
    if not rt:
        selfhost_tts.set_room(getattr(session, "tts", None), ctx.room.name)  # GPU-Bedarf + Logs je Raum
        warm_tts(getattr(session, "tts", None))
        turntiming.attach(session)  # [timing]-Zeile je Nutzer-Turn (nur Zeiten, keine Inhalte)
    if rt:
        from .live import live_base_instructions

        live_instr = live_base_instructions()  # mit Zeit beim Start
        block = vocab_mod.live_block(room_vocab, en=call_lang.is_en())
        agent = RelayAgent(instructions=f"{live_instr}\n\n{block}" if block else live_instr)
    else:
        from .gate import SpeechGate, gate_enabled, load_vad

        gate = SpeechGate(load_vad()) if gate_enabled() else None
        from .core import history_turns
        from .history import HistoryKeeper, gemini_summarizer, summary_enabled

        # Verlauf (#9): letzte N Wechsel + laufende Zusammenfassung (Gemini, ohne Denken)
        summarizer = gemini_summarizer() if summary_enabled() else None
        # Werkzeuge für Deltas Modell (delta_tools.py): Seite steuern, unklare Entscheidung zurück
        from .delta_tools import make_tools

        tool_holder: dict = {}
        if v5:   # v5: fester Kopf aus v5graph (SYSTEM + v4-Anbindung) statt Werksrolle
            from .core import compose as _compose
            from .v5graph import v5_core

            first_instr = _compose(v5_core(None))
        else:
            first_instr = default_persona()
        agent = RelayAgent(instructions=first_instr, gate=gate,
                           history=HistoryKeeper(history_turns(), summarizer),
                           tools=make_tools(tool_holder))
        tool_holder["agent"] = agent
        agent.vocab_fix = vocab_fix or None  # Normal: Korrektur im stt_node (relay.py)
    v5_graph = None
    v5_keeper: list = []  # Graph-Pflege (v5graph.Maintainer), unten gestartet
    v5_tasks: list = []   # ihr Task: endet mit dem Call (_on_call_end, Shutdown, alive)
    if v5:  # v5-Kontext-Graph als eigene Systemnachrichten (relay.RelayAgent.llm_node)
        from .v5graph import RoomGraph

        v5_graph = RoomGraph(system_in_head=True)   # SYSTEM steht schon im Kopf (v5_core)
        agent.v5_graph = v5_graph
    # Eigene Stimme je Operator (opvoice.py), nur Normal: Gemini Live hat eine Session-Stimme.
    voices = None
    if not rt:
        from livekit.agents import MetricsCollectedEvent

        from .opvoice import OperatorVoices

        def _tts_metrics(ev) -> None:  # noqa: ANN001  Kosten der Operator-Stimmen mitzählen
            with contextlib.suppress(Exception):
                session.emit("metrics_collected", MetricsCollectedEvent(metrics=ev))

        voices = OperatorVoices(on_metrics=_tts_metrics)
        # Prefetch auch für Operatoren ohne eigene Stimme: Deltas TTS, gleiche Transforms
        voices.default_tts = getattr(session, "tts", None)
        voices.transforms = getattr(getattr(session, "options", None), "tts_text_transforms", None)
        voices.wish_of = lambda ident: (getattr(ctx.room.remote_participants.get(ident), "attributes",
                                                None) or {}).get("vh.voice")
    # Verlauf des Calls für eigene Agenten (calltranscript.py, Produktentscheidung 06.11.): finale Zeilen nur im
    # Speicher dieses Jobs; Abruf per operator.transcript_request, Delta schickt per send_transcript
    from . import calltranscript as _calltx

    call_tx = _calltx.CallTranscript()
    agent.call_transcript = call_tx
    if getattr(ctx, "add_shutdown_callback", None) is not None:
        async def _call_tx_clear() -> None:   # mit dem Call-Ende weg
            call_tx.clear()
        ctx.add_shutdown_callback(_call_tx_clear)
    handlers = build_relay_handlers(session, agent, room=ctx.room, live=rt, voices=voices)
    # Nach einer gelungenen Weitergabe spricht der Code den festen Satz selbst (relay.say_handoff_direct). Nur
    # im echten Worker eingeschaltet; Notschalter VOICEHOOK_ASK_AGENT_DIRECT=0.
    agent.handoff_direct_on = True
    if getattr(ctx, "add_shutdown_callback", None) is not None and handlers.tells_abort is not None:
        async def _tells_abort() -> None:   # offene Sprechanweisungen: rejected call_ended (delta_tell)
            with contextlib.suppress(Exception):
                handlers.tells_abort("call_ended")
        ctx.add_shutdown_callback(_tells_abort)
    if voices is not None and getattr(ctx, "add_shutdown_callback", None) is not None:
        async def _tts_chars() -> None:  # Kosten-Hebel 3: Zeichen je Call, nur Zahlen
            logger.info("%s room=%s", voices.meter.log_line(), getattr(ctx.room, "name", "-"))
            if voices.cache is not None:
                voices.cache.clear()
        ctx.add_shutdown_callback(_tts_chars)
    routes = topic_dispatch(handlers)
    # Paket vor dem Beitritt seines Absenders (Beitrittsgruß, Bug 07.10.): halten, bis er
    # im Raum ist, sonst spricht Deltas Stimme statt der des Agenten (opvoice.SenderGate).
    from .opvoice import SenderGate

    sender_gate = SenderGate(ctx.room)
    # Letzter Stand von Board/Feed je Operator: neuer oder neu geladener Browser bekommt
    # ihn sofort, nur an sich (boardcache.py, Produktentscheidung 08.10.)
    from .boardcache import BoardCache

    board_cache = BoardCache()
    # Decision Board (decisions.py, Produktentscheidung 10.10.): Entscheidungen der Agenten an die
    # Menschen, Stand nur hier im Speicher; Agenten legen per RPC an, Menschen klicken
    # (delta.decide) oder sagen es Delta ("Daumen hoch für zwei", nur Normal-Modus).
    from .decisions import ACK_IDS_MAX, TOPIC_ACK, TOPIC_LEAVE, TOPIC_VOTE, Hub, chip_label
    from .participants import (
        TOPIC_SESSIONS,  # noqa: PLC0415
        human_name,
    )

    dec_hub = Hub(ctx.room, is_human=is_human, is_operator=is_operator_agent,
                  human_label=human_name, agent_label=chip_label)
    # Neustart im laufenden Call (Deploy, Redispatch, Vorfall 19.10. prime-solar-lumen-WG7Q):
    # Entscheidungen samt Zähler und Board-Cache aus callstate.py zurückholen, VOR register()
    # (erste Anfrage sieht schon den alten Stand), danach an die Menschen im Raum ausspielen.
    # Gesprächsregeln und Fakten des Operators für Delta (deltanotes.py, Produktentscheidung 21.10.): RPC
    # wie das Decision Board, Stand in callstate.py, still in Deltas Kontext (Prompt-Ende).
    from .deltanotes import Hub as NotesHub

    notes_hub = NotesHub(ctx.room, is_operator=is_operator_agent)
    # Fähigkeiten je Konto (account_abilities.py): Konto wie beim Vokabular (Zahler, sonst angemeldeter
    # Ersteller, serverseitig); Gast-Raum ohne Konto: nichts vorladen, nichts schreiben.
    if getattr(agent, "abilities", None) is not None:
        from . import account_abilities

        await asyncio.to_thread(account_abilities.attach, agent.abilities, wallet.account or free.account)
    call_state = _restore_call_state(ctx.room, board_cache, dec_hub, notes_hub.store,
                                     getattr(agent, "abilities", None))
    _arm_say_resume(ctx.room, takeover, handlers, call_state, rt)
    with contextlib.suppress(Exception):
        dec_hub.register()
    with contextlib.suppress(Exception):
        notes_hub.register()
    # Konto-Kanban K2 (kanban_live.py, Plan kanban-konto.md 12): Spiegel der Boards und
    # Entscheidungen ins Konto, RPC vh.tasks, delta.kanban an den Owner, operator.task an den
    # Zuständigen; nur eigene Agenten des Konto-Inhabers (Karte 39). Raum ohne Konto: nichts.
    from . import kanban_account, kanban_live

    kb_live = None
    if kanban_live.enabled():
        kb_live = kanban_live.KanbanLive(ctx.room, dec_hub, account=lambda: kanban_account.account_for_room(ctx.room.name),
                                         is_human=is_human, is_operator=is_operator_agent,
                                         agent_label=chip_label)
        dec_hub.on_kanban_mirror = kb_live.on_decision
        dec_hub.goal_for = kb_live.goal_for            # Ziele (goals.py): Ziel einer Frage, Vererbung
        dec_hub.owner_humans = kb_live.owners          # Kanban-Fragen: nur Konto-Inhaber (Karte 39)
        dec_hub.is_owner_agent = kb_live.owner_ident
        dec_hub.account_for = kb_live.account         # Kanban-Fragen tragen ihr Konto (Kontowechsel)
        agent.kanban_owners = kb_live.owners           # Werkzeug ui: Kanban-Fenster nur beim Inhaber (uicmd)
        with contextlib.suppress(Exception):
            kb_live.register()
        with contextlib.suppress(Exception):
            kb_live.bind()   # Konto schon bekannt: Abo, Nachziehen, Invariante wartet
    card_tr_llm = None
    if handlers.set_card_context is not None:
        # Bild-Kontext für Delta (cardctx.py): Rückfall-Abschrift für Karten ohne context
        # (Gemini mit Bildeingang, wie der Verlaufs-Zusammenfasser), Neustart: Karten nachladen
        from .cardctx import gemini_transcriber

        card_tr = None
        with contextlib.suppress(Exception):   # kein Modell/Schlüssel: Karten bleiben ohne Kontext
            card_tr = gemini_transcriber()
        handlers.set_card_context(card_tr, board_cache.set_card_context, board_cache.card_packets())
        card_tr_llm = getattr(card_tr, "llm", None)
    # Delta-Profil je Konto (EH15PcNA, Inhabers Nr. 10): jeder Call startet mit denselben Regeln, demselben
    # Dauer-Wissen und derselben Takt-Stufe, ohne dass ein Agent sie nachträgt.
    profile: dict = {}
    with contextlib.suppress(Exception):
        from . import delta_profile, kanban_account  # noqa: PLC0415

        acc_p = kanban_account.account_for_room(ctx.room.name)
        if acc_p:
            profile = await asyncio.to_thread(delta_profile.active_for_call, acc_p)
            logger.info("[delta-profile] geladen version=%s regeln=%d dauer=%d takt=%s", profile.get("version"),
                        len(profile.get("rules") or []), len(profile.get("dauer") or []),
                        "ja" if profile.get("takt_stage") else "nein")
            if handlers.takt_seed is not None:
                handlers.takt_seed(profile.get("takt_stage"))
    agent.delta_profile_version = profile.get("version")
    # Zuständigkeits-Roster des Kontos (roster.py, Karte XXXXXXXX): ganzes Roster in Deltas Kontext, jeder
    # signierte eigene Agent, der beitritt, landet darin (Gäste nie).
    roster_cache: dict = {"rows": [], "acc": None}
    with contextlib.suppress(Exception):
        from . import kanban_account as _ka_r  # noqa: PLC0415
        from . import roster as _roster  # noqa: PLC0415

        roster_cache["acc"] = _ka_r.account_for_room(ctx.room.name)
        if roster_cache["acc"]:
            roster_cache["rows"] = await asyncio.to_thread(_roster.rows, roster_cache["acc"])
            logger.info("[roster] geladen eintraege=%d", len(roster_cache["rows"]))
    if handlers.set_roster is not None:
        handlers.set_roster(lambda: roster_cache["rows"])

    async def _roster_seen(p: Any) -> None:
        from . import kanban_live as _kl  # noqa: PLC0415
        from . import roster as _roster  # noqa: PLC0415

        acc = roster_cache["acc"]
        if not acc or not _kl.is_owner_agent(p, acc):
            return
        label = (getattr(p, "attributes", None) or {}).get("vh.name") or getattr(p, "name", "") or ""
        try:
            if await asyncio.to_thread(_roster.note_seen, acc, label):
                roster_cache["rows"] = await asyncio.to_thread(_roster.rows, acc)
        except Exception as e:  # noqa: BLE001
            logger.warning("[roster] eintragen: %s", type(e).__name__)

    def _roster_join(p: Any) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_roster_seen(p))

    ctx.room.on("participant_connected", _roster_join)
    for _p in list(ctx.room.remote_participants.values()):
        _roster_join(_p)
    if handlers.set_delta_notes is not None:
        from .delta_profile import block as _profile_block  # noqa: PLC0415

        def _notes_block(en: bool | None = None, _p=profile) -> str:
            head = _profile_block(_p, en)
            rest = notes_hub.store.block(en)
            return "\n\n".join(x for x in (head, rest) if x)

        handlers.set_delta_notes(_notes_block, notes_hub.store)

        def _notes_changed() -> None:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(handlers.delta_notes_changed())
        notes_hub.store.on_change = _notes_changed
    # Solo (solo.py): offene Entscheidungen gehören zu den Kanälen, aus denen Delta spricht
    if handlers.set_decisions is not None:
        handlers.set_decisions(lambda: [(it.id, it.number, it.question, list(it.options), it.sender)
                                        for it in dec_hub.voice_board().open_items()])
        decided = {"n": sum(1 for it in dec_hub.board.items.values() if it.state == "decided")}

        def _decisions_changed():  # noqa: ANN202
            # Auto-Compact (history.py, Produktentscheidung 23.10.): neue Entscheidung = Thema abgeschlossen
            n = sum(1 for it in dec_hub.board.items.values() if it.state == "decided")
            # v5: kein zweiter Zusammenfasser je Entscheidung, der Graph trägt sie (Knoten
            # entscheidungen, Verlaufs-Abschnitte); verdichtet wird nur an der Schwelle
            if n > decided["n"] and not v5:
                closed = getattr(getattr(agent, "history", None), "topic_closed", None)
                if callable(closed):
                    closed()
            decided["n"] = n
            if v5_graph is not None:   # v5: Klick-Antworten fest in den Graph (ohne Modell)
                for it in list(dec_hub.board.items.values()):
                    if it.state == "decided" and it.answered_via == "click":
                        try:
                            v5_graph.click_decision(it)
                        except Exception as e:  # noqa: BLE001  Graph nie ein Grund, die Entscheidung zu verlieren
                            logger.warning("[v5graph] klick: %s", type(e).__name__)
            return handlers.decisions_changed()

        dec_hub.on_change = _decisions_changed
    # Hintergrund für Delta (Produktentscheidung 19.10. abends): offene Fragen mit context/Schnappschuss
    if handlers.set_decision_board is not None:
        # alle Entscheidungen (offen und beantwortet, awareness.py, Produktentscheidung 21.10.); explain filtert offene
        handlers.set_decision_board(lambda: dec_hub.voice_board().visible())
    if handlers.decision_snapshot is not None:
        dec_hub.snapshot_for = handlers.decision_snapshot
    # Überblick für den Haupt-Agenten (Produktentscheidung 21.10.): Helfer-Boards in RPC_LIST
    if getattr(handlers, "helper_boards", None) is not None:
        dec_hub.boards_for = handlers.helper_boards

    # Sicherheitsnetz gegen versteckte Fragen (question_check.py, Produktentscheidung 20.10.): status/activity
    # aller Agenten prüfen, bei Treffer Rückfrage an den Agenten, nach 90 s Entwurf auf dem Board.
    qnet = _build_qnet(ctx.room, dec_hub, session, rt)

    def _decision_voice(text: str) -> bool:
        """Sprachbefehl fürs Decision Board: fester Satz von Delta, keine LLM-Antwort. Versteht
        der Mensch eine Frage nicht und es gibt keinen Hintergrund, bittet Delta den Anleger, sie
        einfacher zu stellen (decisions.Hub.unclear); mit Hintergrund erklärt Delta (LLM-Turn)."""
        sentence = dec_hub.voice(text)
        if not sentence:
            sentence = _decision_unclear(text)
        if not sentence:
            sentence = dec_hub.lookup(text)
        if not sentence:
            return False
        try:
            session.say(sentence, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[decide] say: %s", type(e).__name__)
        return True

    def _decision_unclear(text: str) -> str | None:
        from .decisions import unclear_number

        opn = dec_hub.voice_board().open_items()
        n = unclear_number(text, opn)
        it = next((i for i in opn if i.number == n), None) if n is not None else None
        if it is None or it.context or it.recent or it.snapshot:
            return None
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(dec_hub.unclear(it.number))
        who = it.who()
        return call_lang.pick(f"Zu Nummer {it.number} habe ich keinen Hintergrund. Ich bitte {who}, "
                              "die Frage einfacher zu stellen.",
                              f"I have no background on number {it.number}. I'm asking {who} to put "
                              "it more simply.")

    async def _decision_unclear_tool(number: int, what: str | None = None,
                                     topic_start: str | None = None) -> str | None:
        """Werkzeug decision_unclear (delta_tools.py): Bitte an den Anleger, fester Satz zurück.
        `what` (Produktentscheidung 23.10.): was genau unklar ist; dazu der Gesprächsabschnitt zur Karte
        (relay.operator_talk_excerpt, deltaroute.excerpt), damit der Anleger gezielt nachbessert."""
        part: list = []
        fn = getattr(agent, "operator_talk_excerpt", None)
        # Ausschnitt nur an einen Anleger des Konto-Inhabers (Karte 39); Gast: nur `what`
        it0 = dec_hub.board.by_number(int(number))
        own = getattr(agent, "operator_target_is_owner", None)
        owner = bool(it0 is not None and callable(own) and own(it0.op, it0.sender or None))
        if what and owner and callable(fn):
            with contextlib.suppress(Exception):
                part = list(fn(topic_start) or [])
        it = await dec_hub.unclear(number, what=what, excerpt=part)
        if it is None:
            return None
        return call_lang.pick(f"Ich bitte {it.who()}, Nummer {it.number} einfacher zu stellen.",
                              f"I'm asking {it.who()} to put number {it.number} more simply.")

    # Agenda (agenda.py, Produktentscheidung 21.10.): "wir gehen die Fragen durch" -> Delta stellt die offenen
    # Fragen selbst der Reihe nach, Antwort gilt für die aktuelle, danach die nächste.
    from .agenda import Agenda

    def _agenda_say(line: str) -> None:
        if rt:
            from .relay import speak_notice

            with contextlib.suppress(Exception):
                session.interrupt(force=True)
            speak_notice(session, line, live=True)
        else:
            session.say(line, allow_interruptions=True)

    # Leerlauf-Auslöser (Produktentscheidung 22.10.): nur Normal-Modus, busy = laufendes Thema/Ansage wartet (relay)
    # gate: gemeinsame Drossel aller automatischen Ansagen (#645, relay AutoVoice)
    agenda = Agenda(dec_hub, _agenda_say, busy=None if rt else handlers.idle_busy,
                    gate=None if rt else handlers.auto_voice,
                    idle_s=0.0 if rt else None)
    dec_hub.agenda = agenda
    # nie vorlesen, was der Nutzer schon beantwortet hat (already_answered.py, Produktentscheidung 26.10.)
    from . import already_answered

    already_answered.guard_agenda(agenda, handlers.user_log, _agenda_say, en=call_lang.is_en)
    # Entscheidungsrunde überlebt den Handover (Board.round aus callstate, _restore_call_state)
    with contextlib.suppress(Exception):
        agenda.restore()

    # Sicherheitsdesign Stimm-Entscheidungen (voiceauth.py, Produktentscheidung 22.10.): Sprecher = Teilnehmer-ID
    # der transkribierten Audiospur, nur der Raum-Owner setzt Karten per Stimme. Die letzte
    # Äußerung bleibt nur im Speicher (Grundlage für decide_answer), nie im Log.
    from . import voiceauth

    last_turn: dict = {"text": None, "speaker": None, "at": None}

    def _turn_speaker() -> str | None:
        linked = getattr(getattr(session, "_room_io", None), "linked_participant", None)
        ident = getattr(linked, "identity", None)
        if ident:
            return ident
        hs = [p.identity for p in ctx.room.remote_participants.values() if is_human(p)]
        return hs[0] if len(hs) == 1 else None

    # Kanban (kanban_delta.py, Produktentscheidung 23.10.): eigener Wortlaut-Puffer, nur der laufende Turn,
    # geleert, sobald Delta fertig gesprochen hat; nie Log, nie callstate (kanban-konto.md 26).
    from . import kanban_delta

    kb_turn = kanban_delta.TurnBuffer()

    def _note_turn(text: str, key: object = None) -> None:
        last_turn.update(text=text, speaker=_turn_speaker(), at=time.monotonic())
        if handlers.user_log is not None:
            handlers.user_log.add(text)   # already_answered.py: nie fragen, was schon gesagt ist
        dec_hub.note_heard(key, last_turn["speaker"])   # Bezug eines Ja/Nein (P1 23.10.)
        kb_turn.note(text, last_turn["speaker"])

    dec_hub.speaker_for = lambda: last_turn["speaker"] if last_turn["at"] is not None else _turn_speaker()
    dec_hub.voice_auth = lambda spk: voiceauth.room_check(ctx.room, is_human, spk)
    # Hintergrundsprache (speaker.PrimarySpeakerFilter) und Anrede an Helfer (relay.helper_target):
    # dann setzt Delta nichts per Stimme ohne Rückfrage bzw. gar nicht (P1 23.10.)
    # foreign_n statt dropped_n: seit #688 ist Drop AUS, dropped_n blieb 0 und die Rückfrage griff nie
    dec_hub.background_n = lambda: getattr(getattr(agent, "speakers", None), "foreign_n", 0)
    dec_hub.helper_target = lambda t: (getattr(agent, "operator_helper_target", None) or (lambda _t: {}))(t)

    def _decide_answer_tool(number, verdict, option, text) -> str:  # noqa: ANN001
        at = last_turn["at"]
        return dec_hub.answer(number, verdict, option, text, utterance=last_turn["text"],
                              speaker=last_turn["speaker"],
                              utterance_age_s=None if at is None else time.monotonic() - at)

    def _decide_round_tool(action: str) -> str:
        en = call_lang.is_en()
        if action == "stop":
            agenda.stop()
            return "Round ended, say nothing more." if en else "Runde beendet, sag nichts weiter."
        if action == "next" and agenda.active:
            agenda.pending_next = False
            agenda._ask()
            return "The next card is being read out, say nothing more." if en else "Die nächste Karte wird vorgelesen, sag nichts weiter."
        res = agenda.start("owner")
        if res == "empty":
            return "No cards are open, say nothing more." if en else "Keine Karte offen, sag nichts weiter."
        return "The round runs, the card is being read out, say nothing more." if en else "Die Runde läuft, die Karte wird vorgelesen, sag nichts weiter."

    def _decide_undo_tool(number) -> str:  # noqa: ANN001
        from .decisions import ANSWER_TURN_S

        at, said = last_turn["at"], str(last_turn["text"] or "")
        if at is None or time.monotonic() - at > ANSWER_TURN_S or not _UNDO_WORD.search(said):
            return call_lang.pick("Zurücknehmen nur, wenn du es gerade selbst gesagt hast.",
                                  "I only take it back right after you said so yourself.")
        return dec_hub.undo_voice(number, last_turn["speaker"])

    kb_store = kanban_delta.load_store() if (kanban_delta.enabled() and not rt) else None
    kb_ann = None
    kb_bind: Callable[[], None] | None = None
    kb_on_peer: Callable[..., None] | None = None   # Teilnehmer kam/ging: Kanban-Block neu (Gast-Schutz)
    if kb_store is not None:
        def _kb_account() -> str | None:   # mit K2: EINE Quelle (kanban_account.account_for_room)
            return kb_live.account() if kb_live is not None else (wallet.account or free.account)

        # Eigener Agent / Owner-Mensch: mit K2 die strengere Prüfung (Merkmal UND Konto-Tag, kanban_live)
        _kb_own_agent = kb_live.owner_agent if kb_live is not None else kanban_delta.is_owner_agent
        _kb_own_human = ((lambda p: getattr(p, "identity", None) in kb_live.owners())
                         if kb_live is not None else None)

        def _kb_guest() -> bool:   # Karte 39: Gast-Mensch, Gast-Agent oder kein signierter Owner im Raum
            return kanban_delta.kanban_muted(ctx.room.remote_participants.values(), is_human,
                                             dec_hub._is_operator, dec_hub._agent_label,
                                             owner_agent=_kb_own_agent, owner_human=_kb_own_human)

        def _kb_hub(key: str, text: str, instruction: str) -> bool:
            fn = getattr(agent, "hub_announce", None)   # fehlt ohne #852 bzw. False bei Knotenpunkt aus
            facts = list(getattr(kb_ann, "last_facts", None) or [])   # Häppchen-Belege für claimcheck
            return bool(callable(fn) and fn(key, text, None, instruction=instruction, evidence=facts))

        kb_ann = kanban_delta.Announcer(store=kb_store, account=_kb_account, say=_agenda_say,
                                        busy=handlers.idle_busy, en=call_lang.is_en,
                                        guest_listening=_kb_guest,
                                        # menschlich gebündelt; Delta formuliert über den Knotenpunkt
                                        # (relay hub_announce, #852), sonst Gruppen-Satz per say
                                        human=kanban_delta.human_on(), hub=_kb_hub)
        def _kb_split() -> tuple[list, bool]:   # 10d/10e: nur Agenten und Relay-Helfer des Inhabers
            helpers = []
            if callable(getattr(handlers, "helper_owners", None)):
                with contextlib.suppress(Exception):
                    helpers = handlers.helper_owners()
            return kanban_delta.room_split(ctx.room.remote_participants.values(), dec_hub._is_operator,
                                           dec_hub._agent_label, helpers, owner_agent=_kb_own_agent)

        def _kb_room_agents() -> list:   # Zuständige nur aus eigenen Agenten und Helfern, nie Gäste
            return _kb_split()[0]

        def _kb_ask(question: str, options: list[str], context: str | None) -> tuple[str, int] | None:
            it = dec_hub.create_kanban(question, options, context)   # Store hat kein Board (10.4)
            return (it.id, it.number) if it is not None else None

        # Hub meldet die Kanban-Rückfrage mit kanban_ask=True an den Store (nur der Hub setzt es, 10f)
        dec_hub.on_kanban_decision = lambda it, change, **kw: (
            kb_store.on_decision(_kb_account(), ctx.room.name, it, change, **kw) if _kb_account() else None)

        kb_voice = kanban_delta.KanbanVoice(store=kb_store, room=ctx.room.name, account=_kb_account,
                                            auth=lambda spk: voiceauth.room_check(ctx.room, is_human, spk),
                                            turn=kb_turn, en=call_lang.is_en, announcer=kb_ann, ask_board=_kb_ask,
                                            room_agents=_kb_room_agents,
                                            sensitive=lambda t: voiceauth.is_sensitive(
                                                types.SimpleNamespace(question=t)))

        def _kanban_tool(op: str, **kw) -> str:  # noqa: ANN003
            if op == "task_propose":
                return kb_voice.propose(**kw)
            return kb_voice.command(op, **kw)

        agent.operator_kanban = _kanban_tool

        async def _goal_tool(*, title: str | None = None, done_when: str | None = None, nr: int | None = None,
                             state: str | None = None) -> str:
            """Delta-Werkzeug goal_propose (Leitsterne): nur nach einer frischen Äußerung des Inhabers
            (kb_voice._gate), Wirkung erst mit seinem Klick (click_only)."""
            en = call_lang.is_en()
            _said, why_not = kb_voice._gate()
            if why_not or kb_live is None:
                return kanban_delta.refusal(why_not or "unavailable", en=en)
            from . import kanban_store as _ks  # noqa: PLC0415

            r = await kb_live.propose_goal(_ks.Actor("delta_voice", "delta", "Delta", "voice"),
                                           title=title, done_when=done_when, nr=nr, state=state)
            if r.get("ok"):
                return r.get("sentence") or ""
            return (("That guiding star is too long, please say it shorter." if en
                     else "Der Leitstern ist zu lang, sag ihn bitte kürzer.") if r.get("code") == 422 else
                    kanban_delta.refusal("unavailable", en=en))

        agent.operator_goal = _goal_tool

        # Delta-Block "Leitsterne" (goals.delta_block) direkt nach dem Kern; Gast im Raum: nur Titel
        if kb_live is not None and getattr(handlers, "set_goals_context", None) is not None:
            from . import goals as _goals  # noqa: PLC0415

            handlers.set_goals_context(lambda: _goals.delta_block(kb_live.leitsterne_rows(), en=call_lang.is_en(),
                                                                  guest=_kb_guest()))

            async def _leit_changed(_rows) -> None:  # noqa: ANN001
                if handlers.kanban_changed is not None:
                    await handlers.kanban_changed()

            kb_live.on_leitsterne = _leit_changed
            if kb_live.leitsterne_rows():
                asyncio.create_task(_leit_changed(None))

        def _on_kanban_answer(it, origin) -> None:  # noqa: ANN001
            kb_ann.say_later(filter(None, [kb_voice.resolve(it, origin)]))
            if kb_live is not None and getattr(it, "click_only", False):   # Leitstern gesetzt/erreicht/verworfen
                asyncio.create_task(kb_live.leitsterne())
                acc_ = kb_live.account()
                if acc_:   # Konto-Ziele der Seite (delta.goals reset): angepinnt/geschlossen sofort sichtbar
                    asyncio.create_task(kb_live.push_goals(acc_))

        # Antwort auf eine Kanban-Rückfrage (Klick oder decide_answer) -> resolve_pending (10.4)
        dec_hub.on_kanban = _on_kanban_answer
        _kb_loop = asyncio.get_running_loop()

        # Delta sucht im Kanban (kanban_read.py, Produktentscheidung 06.11.): Zähler in den Instruktionen + kanban_search.
        # Nur lesen; Gast im Raum -> keine Inhalte bzw. Ablehnung (dieselbe Prüfung wie die Ansagen).
        from . import kanban_read

        kb_read = None
        kb_read_sub: dict = {"acc": None, "unsub": None, "queued": False}
        if kanban_read.enabled():
            kb_read = kanban_read.KanbanRead(store=kb_store, account=_kb_account, guest=_kb_guest,
                                             en=call_lang.is_en, room=ctx.room.name)
            agent.operator_kanban_search = kb_read.asearch   # Store im Thread (event loop blocked in _all)

        # Delta sucht selbst im Wissen des Inhabers (wissen.py, Produktentscheidung 09.12.): Werkzeug wissen_search nur,
        # wenn das Konto Einträge hat; Zeile mit Anzahl und Nachschlag-Regel in den Instruktionen.
        from . import wissen as _wissen

        # gap_fn: Frage ohne Antwort im Wissen als Wissenslücke für den Abend-Digest (Karte XXXXXXXX)
        wi_read = _wissen.WissenRead(account=_kb_account, guest=_kb_guest, en=call_lang.is_en,
                                     gap_fn=_wissen.luecke_merken)
        wi_tool = _wissen.make_tool(tool_holder) if _wissen.enabled() else None
        agent.operator_wissen_search = wi_read.search
        agent.operator_wissen_reader = wi_read   # Absage-Netz ohne Agent: erst im Wissen suchen (relay._no_agent)

        def _wi_announce() -> None:
            """Fester Ansagesatz vor der Suche (wissen.ANNOUNCE), nicht in Deltas Verlauf; nicht bei Gast."""
            if _kb_guest() or not _kb_account():
                return
            line = _wissen.ANNOUNCE[1 if call_lang.is_en() else 0]
            try:
                session.say(line, allow_interruptions=True, add_to_chat_ctx=False)
            except TypeError:
                session.say(line, allow_interruptions=True)

        agent.operator_wissen_announce = _wi_announce

        def _wi_bind() -> None:
            """Konto gebunden: Anzahl lesen, Werkzeug an- bzw. abbinden (wie web_search)."""
            upd = getattr(agent, "update_tools", None)
            if wi_tool is None or not callable(upd):
                return
            new = _wissen.bind_tools(list(getattr(agent, "tools", []) or []), wi_tool, wi_read)
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(upd(new))
            logger.info("[wissen] werkzeug=%s eintraege=%d", "an" if wi_tool in new else "aus", wi_read.n)

        if handlers.set_kanban_context is not None:
            handlers.set_kanban_context(_wissen.context_source(kb_read.block if kb_read is not None else None,
                                                               wi_read))
        if kb_read is not None and handlers.kanban_changed is not None:
            kb_read.on_change = handlers.kanban_changed   # refresh mit neuem Stand (auch Server/MCP) -> Kontext nach

        def _kb_read_changed(*_a) -> None:  # noqa: ANN002
            """Kanban-Ereignis bzw. Teilnehmer kam/ging: Block neu, Deltas Kontext still nachziehen (einmal je Schub)."""
            if kb_read is None:
                return
            kb_read.invalidate()
            if kb_read_sub["queued"] or handlers.kanban_changed is None:
                return
            kb_read_sub["queued"] = True

            async def _go() -> None:
                await asyncio.sleep(0.5)
                kb_read_sub["queued"] = False
                with contextlib.suppress(Exception):
                    await kb_read.refresh(notify=False)   # im Thread; block() liest auf der Schleife nie selbst
                with contextlib.suppress(Exception):
                    await handlers.kanban_changed()
            _kb_loop.create_task(_go())

        kb_on_peer = _kb_read_changed if kb_read is not None else None

        def _kb_read_bind() -> None:
            acc = _kb_account()
            if kb_read is None or not acc or kb_read_sub["acc"] == acc:
                return
            if callable(kb_read_sub["unsub"]):
                with contextlib.suppress(Exception):
                    kb_read_sub["unsub"]()
            sub = getattr(kb_store, "subscribe", None)
            if callable(sub):
                with contextlib.suppress(Exception):
                    kb_read_sub["unsub"] = sub(acc, lambda _ev: _kb_loop.call_soon_threadsafe(_kb_read_changed))
            kb_read_sub["acc"] = acc
            kb_read.invalidate()
            kb_read.bind()   # Kaltstart: sofort im Thread laden, danach Kontext nachschieben (nicht erst nach 0,5 s)

        def kb_bind() -> None:  # noqa: F811
            """Konto gebunden: Abo + Nachholen + gemerkte Vorschläge (10.5). Übergabe an K2 (dev-3):
            beim Ereignis "Konto gebunden" (TOPIC_PAYER) genau diese Funktion rufen; idempotent."""
            if not _kb_account():
                return
            kb_ann.bind(ctx.room.name, lambda ev: _kb_loop.call_soon_threadsafe(kb_ann.offer, [ev]))
            kb_ann.say_later(kb_voice.bind())
            _kb_read_bind()
            _wi_bind()

        kb_bind()
        if getattr(ctx, "add_shutdown_callback", None) is not None:
            async def _kb_close(*_a) -> None:  # noqa: ANN002
                kb_ann.close()
                if callable(kb_read_sub["unsub"]):
                    with contextlib.suppress(Exception):
                        kb_read_sub["unsub"]()

            ctx.add_shutdown_callback(_kb_close)

    if not rt:
        agent.operator_decision = lambda t: agenda.handle(t) or _decision_voice(t)
        agent.operator_decision_unclear = _decision_unclear_tool
        agent.operator_decide_answer = _decide_answer_tool
        agent.signed_owner = dec_hub._signed_owner   # delta.filtered nur an den signierten Owner (Review #924)
        agent.operator_decide_round = _decide_round_tool
        agent.operator_decide_undo = _decide_undo_tool
        # Entscheidungs-Werkzeuge nur gebunden, wenn sie gebraucht werden (delta_tools.DECISION_TOOLS)
        agent.decision_tools_needed = lambda: dec_hub.board.tools_needed() or bool(agenda.active)

    def _decision_live(text: str) -> None:
        """Live (Bug 20.10.: "Ja, ist freigegeben" blieb offen): on_user_turn_completed läuft dort
        nicht, Gemini kennt das Board nicht. Der Worker entscheidet (Code), bricht Geminis eigene
        Antwort ab und sagt den festen Satz (Bestätigung bzw. Rückfrage)."""
        sentence = dec_hub.voice(text) or dec_hub.lookup(text)
        if not sentence:
            return
        from .relay import speak_notice

        with contextlib.suppress(Exception):
            session.interrupt(force=True)
        speak_notice(session, sentence, live=True)

    # Call-Sprache im laufenden Call umschalten (langswitch.py, Bug 17.10. ALK2): Umschalter im
    # Browser (TOPIC_LANG, nur Menschen) oder Sprachbefehl. Der Worker schreibt vh.lang in die
    # Raum-Metadaten; room_metadata_changed stellt dann STT, TTS, Prompt, Operator-Stimmen und
    # den Operator-Kontext um. Bridge/MCP und Browser lesen dasselbe Ereignis.
    from .langswitch import TOPIC_LANG, LangSwitch, confirm_sentence, parse_lang
    from .voice import switch_voice

    async def _lang_publish(dest: list[str] | None = None, via: str = "", ready: bool = False) -> None:
        """ready=True: STT, Stimme und Prompt stehen auf `lang`; die Seite gibt ihre Sperre
        (Overlay "Ich wechsle gerade die Sprache ...", Mikro aus) erst dann frei."""
        ids = dest if dest is not None else human_identities(ctx.room)
        if not ids:
            return
        body = {"lang": call_lang.current(), "via": via}
        if ready:
            body["ready"] = True
        with contextlib.suppress(Exception):
            await ctx.room.local_participant.publish_data(
                payload=json.dumps(body).encode(),
                topic=TOPIC_LANG, reliable=True, destination_identities=ids)

    async def _apply_lang(new: str) -> None:
        call_lang.set_current(new)
        logger.info("[lang] room=%s lang=%s (im Call umgestellt)", ctx.room.name, new)
        if not rt:
            switch_voice(getattr(session, "stt", None), getattr(session, "tts", None), new)
            if voices is not None:
                voices.relang()
                solo_voice["cur"] = None  # switch_voice hat Deltas Stimme zurückgesetzt
                _solo_voice([p for p in ctx.room.remote_participants.values() if is_visible_operator(p)])
        if handlers.relang is not None:  # Live per Sprache: Gemini hat schon geantwortet
            await handlers.relang(new, confirm=lang_switch.last_via != "voice")
        if not rt:  # Live: Gemini bestätigt selbst (live_lang_user)
            with contextlib.suppress(Exception):
                session.say(confirm_sentence(new), allow_interruptions=True)
        for p in list(ctx.room.remote_participants.values()):
            _send_context(p, switch=True)
        await _lang_publish(via="switch", ready=True)

    # Ein Schreiber für vh.lang und vh.listen_only (roommeta.py, Karte XXXXXXXX): Lock je Raum, Soll-Werte
    # über der lokalen Kopie, fehlt "hört nur zu" nach einem fremden Schreibvorgang, wird es neu gesetzt.
    from .roommeta import RoomMeta

    async def _put_room_metadata(meta: str) -> None:
        from livekit import api as lk_api

        await ctx.api.room.update_room_metadata(
            lk_api.UpdateRoomMetadataRequest(room=ctx.room.name, metadata=meta))

    room_meta = RoomMeta(ctx.room, write=_put_room_metadata)

    async def _write_lang_metadata(meta: str) -> None:
        await room_meta.set_lang(call_lang.from_room_metadata(meta))

    lang_switch = LangSwitch(ctx.room, write=_write_lang_metadata, apply=_apply_lang,
                             current=call_lang.current())
    ctx.room.on("room_metadata_changed", lang_switch.on_metadata)
    ctx.room.on("room_metadata_changed", room_meta.on_metadata)

    def _lang_cmd(text: str) -> str | None:
        from .delta_turn import strip_address

        if not isinstance(text, str):
            return None
        from .humanstate import strip_listen

        rest = strip_address(text) or text
        # strip_address nimmt ", Delta?" samt Fragezeichen: Frage bleibt Frage
        q = rest + ("?" if "?" in text and "?" not in rest else "")
        # "sprich Englisch und hör nur zu": nur die Sprache wechselt (Review #1139, Sprache hat Vorrang)
        return parse_lang(q) or parse_lang(strip_listen(q))

    async def _on_lang_packet(packet) -> None:  # noqa: ANN001
        """Browser-Umschalter: {lang} stellt um, {get: true} fragt den Stand ab."""
        p = getattr(packet, "participant", None)
        if p is None or not is_human(p):
            logger.info("[lang-switch] paket ignoriert (kein Mensch)")
            return
        try:
            data = json.loads(bytes(packet.data).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(data, dict):
            return
        if data.get("get") is True:
            await _lang_publish([p.identity])
            return
        if not await lang_switch.request(data.get("lang"), "ui"):
            await _lang_publish([p.identity], via="failed")  # Browser zeigt "ab nächstem Call"
            return
        await _lang_publish([p.identity], via="ack", ready=True)  # Stand (Browser: schon so -> nicht mehr warten)

    def _lang_voice(text: str) -> bool:
        """Sprachbefehl ("sprich Deutsch", "switch to English"): True = erkannt, keine
        LLM-Antwort. Gleiche Sprache: nur der feste Satz."""
        new = _lang_cmd(text)
        if new is None:
            return False
        logger.info("[lang-switch] sprachbefehl -> %s", new)
        if new == lang_switch.applied:
            with contextlib.suppress(Exception):
                session.say(confirm_sentence(new), allow_interruptions=True)
            return True
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(lang_switch.request(new, "voice"))
        return True

    if not rt:
        agent.operator_lang_voice = _lang_voice

    def is_lang_command(text: str) -> bool:
        return _lang_cmd(text) is not None

    def _lang_voice_live(text: str) -> None:
        """Live: Gemini hört den Befehl selbst und antwortet; der Worker stellt Metadaten,
        Kontext und Oberfläche nach (ohne festen Satz, ohne StopResponse)."""
        new = _lang_cmd(text)
        if new is None or new == lang_switch.applied:
            return
        logger.info("[lang-switch] sprachbefehl (live) -> %s", new)
        asyncio.create_task(lang_switch.request(new, "voice"))

    # Mikro/Ton aus, weg (humanstate.py, Produktentscheidung 19.10. abends): die Seite schickt ihren Zustand,
    # der Worker setzt ihn als Attribute am Menschen (Browser-Tokens dürfen keine eigenen Attribute
    # setzen, sonst könnte ein Browser sich vh.role=agent geben). Alle Seiten, Bridge und CLI lesen sie.
    from .humanstate import ATTR_AWAY, ATTR_MIC, ATTR_SPEAKER, TOPIC_HUMAN

    async def _set_human_attrs(p, attrs: dict) -> None:  # noqa: ANN001
        """Attribute am Menschen setzen (Browser dürfen es nicht selbst); alle Seiten, Bridge und CLI lesen sie."""
        cur = dict(getattr(p, "attributes", None) or {})
        if not attrs or all(cur.get(a) == v for a, v in attrs.items()):
            return
        logger.info("[human-state] %s", " ".join(f"{a.split('.')[-1]}={v}" for a, v in sorted(attrs.items())))
        try:
            from livekit import api as lk_api

            await ctx.api.room.update_participant(lk_api.UpdateParticipantRequest(
                room=ctx.room.name, identity=p.identity, attributes=attrs))
        except Exception as e:  # noqa: BLE001  ohne Server-API: wenigstens Delta weiß es
            logger.warning("[human-state] attribute: %s", type(e).__name__)
            with contextlib.suppress(Exception):
                p.attributes.update(attrs)
            _sync_role()

    def set_listen_only(p, on: bool, via: str) -> bool:  # noqa: ANN001
        """"Delta hört nur zu" (Karte XXXXXXXX): nur der Inhaber (signiert vh.owner=1) setzt es, für den ganzen
        Raum. Andere: abgelehnt, sichtbar im Log. True = angenommen."""
        if p is None or not speaker_owner(p):
            logger.info("[listen-only] abgelehnt via=%s: nicht der Inhaber", via)
            return False
        asyncio.create_task(_write_listen_meta(on, via))
        return True

    async def _write_listen_meta(on: bool, via: str) -> None:
        """In die Raum-Metadaten (übersteht Neuladen und Wiederbeitritt, Review #1139 B3); andere Schlüssel
        bleiben. room_metadata_changed schickt den neuen Zustand an Relay und Browser."""
        try:
            await room_meta.set_listen(on)   # Lock + Soll-Wert (roommeta.py, Karte XXXXXXXX)
        except Exception as e:  # noqa: BLE001
            logger.warning("[listen-only] Metadaten %s via=%s: %s", "an" if on else "aus", via, type(e).__name__)
            return
        logger.info("[listen-only] %s via=%s", "an" if on else "aus", via)

    async def _on_human_packet(packet) -> None:  # noqa: ANN001
        from .humans import is_human as _is_h

        p = getattr(packet, "participant", None)
        if p is None or not _is_h(getattr(p, "identity", "") or "", getattr(p, "kind", None),
                                  dict(getattr(p, "attributes", None) or {})):
            return
        try:
            data = json.loads(bytes(packet.data).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("listen_only"), bool):   # Knopf "Delta hört nur zu" (nur Inhaber)
            set_listen_only(p, data["listen_only"], "knopf")
        attrs = {a: "1" if data.get(k) is True else "0"
                 for k, a in (("mic_muted", ATTR_MIC), ("speaker_muted", ATTR_SPEAKER), ("away", ATTR_AWAY))
                 if isinstance(data.get(k), bool)}
        await _set_human_attrs(p, attrs)

    # Stimme aus dem Burger-Menü (deltavoice.py, Produktentscheidung 19.10. live): nur Menschen, nur Normal/Solo.
    # Deltas Session-TTS per update_options (kein Reconnect, ab dem nächsten Satz); Solo: die
    # EINE Stimme des Calls für den Rest des Calls; Normal: Deltas Stimme, Operatoren weichen aus.
    from . import deltavoice

    def _on_voice_packet(packet) -> None:  # noqa: ANN001
        from .humans import is_human as _is_h

        p = getattr(packet, "participant", None)
        if rt or voices is None or p is None or not _is_h(
                getattr(p, "identity", "") or "", getattr(p, "kind", None), dict(getattr(p, "attributes", None) or {})):
            return
        try:
            data = json.loads(bytes(packet.data).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return
        short = deltavoice.parse(data.get("voice")) if isinstance(data, dict) else None
        raw = str(data.get("voice") or "")[:40] if isinstance(data, dict) else ""
        if short is None:
            logger.info("[voice-pick] ungültig, ignoriert")
            # Seite sagt es dem Menschen (Live-Test 28.10.: Wahl still verworfen, Leda blieb)
            _voice_ack(p, raw, False)
            return
        ops = [q for q in ctx.room.remote_participants.values() if is_visible_operator(q)]
        try:
            solo_voice["cur"] = deltavoice.apply_pick(
                short, voices, getattr(session, "tts", None), solo_voice["cur"],
                solo=solo_mode.is_solo(), agent=_solo_lead(ops))
        except Exception as e:  # noqa: BLE001  ohne Umstellung spricht die alte Stimme weiter
            logger.warning("[voice-pick] tts: %s", type(e).__name__)
            return
        logger.info("[voice-pick] delta voice=%s solo=%s", solo_voice["cur"], solo_mode.is_solo())
        _voice_ack(p, raw, True)
        # Wahl am Menschen halten (Raum-Zustand): der nächste Worker (Handover/Rejoin) übernimmt sie
        attrs = {deltavoice.ATTR: deltavoice.attr_value(short)}
        if (getattr(p, "attributes", None) or {}).get(deltavoice.ATTR) != attrs[deltavoice.ATTR]:
            asyncio.create_task(_persist_voice(p, attrs))

    def _voice_ack(p, voice: str, ok: bool) -> None:  # noqa: ANN001
        """delta.voice.ack {voice, ok} an den Menschen, der gewählt hat (Stimmen-Fenster)."""
        payload = json.dumps({"voice": voice, "ok": ok}).encode()

        async def _send() -> None:
            try:
                await ctx.room.local_participant.publish_data(
                    payload=payload, topic="delta.voice.ack", destination_identities=[p.identity])
            except Exception as e:  # noqa: BLE001
                logger.debug("[voice-pick] ack: %s", type(e).__name__)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_send())

    async def _persist_voice(p, attrs: dict) -> None:  # noqa: ANN001
        try:
            from livekit import api as lk_api

            await ctx.api.room.update_participant(lk_api.UpdateParticipantRequest(
                room=ctx.room.name, identity=p.identity, attributes=attrs))
        except Exception as e:  # noqa: BLE001  ohne Server-API: wenigstens dieser Worker weiß es
            logger.warning("[voice-pick] attribute: %s", type(e).__name__)
            with contextlib.suppress(Exception):
                p.attributes.update(attrs)

    async def _publish_board_fixes(fixes: list) -> None:
        """Korrekturpakete des Board-Cache (ttl_s abgelaufen, Session-Ende): als replay-Paket an die
        Menschen (kein Chip-Puls) und als normales Paket in Deltas Sicht, damit auch Delta den
        Eintrag nicht mehr kennt. Fehler stören nie den Call."""
        humans = human_identities(ctx.room)
        for sender, topic, obj in fixes:
            if humans:
                with contextlib.suppress(Exception):
                    await ctx.room.local_participant.publish_data(
                        payload=board_cache.correction_payload(sender, obj, topic), topic=topic,
                        reliable=True, destination_identities=humans)
            handler = routes.get(topic)
            part = ctx.room.remote_participants.get(sender)
            if handler is not None and part is not None:
                pkt = types.SimpleNamespace(topic=topic, participant=part, kind=None,
                                            data=json.dumps(obj, ensure_ascii=False).encode("utf-8"))
                with contextlib.suppress(Exception):
                    sender_gate.dispatch(handler, pkt)

    def _on_leave_packet(packet) -> None:  # noqa: ANN001
        """operator.leave {sub?}: der Agent (ohne sub) bzw. sein Helfer `sub` beendet die Session
        (leave, Helfer-Zugang abgelaufen). Board weg, beantwortete Karten ausgeblendet, unbeantwortete
        als "offen geblieben" geschlossen (decisions.Board.end_session)."""
        who = packet.participant.identity
        sub = None
        with contextlib.suppress(Exception):
            obj = json.loads(bytes(packet.data).decode("utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("sub"), str) and obj["sub"].strip():
                sub = " ".join(obj["sub"].split())
        n = dec_hub.on_operator_left(who, sub, terminal=True)
        fixes = board_cache.end(who, sub)
        logger.info("[leave] helper=%s boards=%d cards=%d", sub is not None, len(fixes), n)
        if fixes:
            asyncio.create_task(_publish_board_fixes(fixes))

    def _on_client_audio(packet) -> None:  # noqa: ANN001
        """client.audio.stats: Wiedergabe-Zahlen aus dem Browser des Menschen, eine Logzeile (clientaudio)."""
        from . import clientaudio
        from .humans import is_human as _is_h

        p = getattr(packet, "participant", None)
        if p is None or not _is_h(getattr(p, "identity", "") or "", getattr(p, "kind", None),
                                  dict(getattr(p, "attributes", None) or {})):
            return
        stats = clientaudio.parse(packet.data)
        if stats is not None:
            logger.info(clientaudio.log_line(ctx.room.name, p.identity, stats))

    def _on_sessions_packet(packet) -> None:  # noqa: ANN001
        """Sessions im Call (watch_sessions.py, vom Server per SendData): nur vom Server selbst
        (participant None), nie von Teilnehmern. Delta-Kontext aktualisiert sich (relay.on_sessions)."""
        if packet.participant is not None or handlers.on_sessions is None:
            return
        with contextlib.suppress(Exception):
            obj = json.loads(bytes(packet.data).decode("utf-8"))
            rows = obj.get("sessions") if isinstance(obj, dict) else None
            if isinstance(rows, list):
                sess = [(str(r.get("name") or ""), str(r.get("topic") or "")) for r in rows
                        if isinstance(r, dict) and r.get("name")]
                asyncio.create_task(handlers.on_sessions(sess))

    @ctx.room.on("data_received")
    def _on_data(packet) -> None:  # noqa: ANN001
        if packet.topic == "client.audio.stats":
            with contextlib.suppress(Exception):   # Telemetrie stört nie den Call
                _on_client_audio(packet)
            return
        if packet.topic == deltavoice.TOPIC_VOICE:
            _on_voice_packet(packet)
            return
        if packet.topic == TOPIC_SESSIONS:
            _on_sessions_packet(packet)
            return
        if packet.topic == TOPIC_LANG:
            asyncio.create_task(_on_lang_packet(packet))
            return
        if packet.topic == TOPIC_HUMAN:
            asyncio.create_task(_on_human_packet(packet))
            return
        if packet.topic == _calltx.TOPIC_REQUEST:   # Verlauf-Abruf: nur eigene Agenten, Antwort nur an ihn
            if packet.participant is not None:
                asyncio.create_task(_calltx.on_request(
                    call_tx, ctx.room.local_participant.publish_data, packet.participant, packet.data,
                    lambda p: is_operator_agent(p) and kanban_delta.is_owner_agent(p)))
            return
        if packet.topic == "operator.card" and handlers.on_card is not None and (
                packet.participant is None or is_operator_agent(packet.participant)):
            # neue Karte = neue Info: Delta sagt sie einmal kurz an (relay.on_card, Produktentscheidung 23.10.)
            with contextlib.suppress(Exception):
                handlers.on_card(getattr(packet.participant, "identity", None), packet.data)
        if packet.participant is None and packet.topic == "operator.card":
            # Helfer-Karte vom Server selbst (CLI-Raum, bridge_routes.server_card, 22.10.):
            # merken, damit ein neu geladener Browser sie wiederbekommt
            board_cache.note(packet.topic, "server", packet.data)
            return
        if is_operator_agent(packet.participant):
            ops_reactions.on_packet(packet.topic, packet.participant.identity)
            if packet.topic == "operator.say":  # Folge-Turns gehen an den, der zuletzt sprach
                from . import addressing as _addr_ctx

                _addr_ctx.CONTEXT.spoke(packet.participant.identity, time.monotonic())
            board_cache.back(packet.participant.identity)  # Paket vor participant_connected
            if packet.topic == TOPIC_LEAVE:   # Session-Ende (Board-Hygiene): Board und offene Karten abräumen
                _on_leave_packet(packet)
                return
            fix = board_cache.note(packet.topic, packet.participant.identity, packet.data)
            if fix:   # Paket trug abgelaufene Einträge (ttl_s): bereinigte Fassung hinterherschicken
                asyncio.create_task(_publish_board_fixes([fix]))
            dec_hub.on_operator_packet(packet.topic, packet.participant.identity)
            if kb_live is not None:
                with contextlib.suppress(Exception):   # nie den Paketweg stören
                    kb_live.on_packet(packet.topic, packet.participant, packet.data)
            if qnet is not None:
                with contextlib.suppress(Exception):   # nie den Paketweg stören
                    qnet.on_packet(packet.topic, packet.participant.identity, packet.data)
        if packet.topic == kanban_live.TOPIC_GOALS_PING:   # Leitsterne geändert (Server/HTTP): neu lesen, kein Inhalt
            if kb_live is not None:
                with contextlib.suppress(Exception):
                    kb_live.on_goals_ping(packet.participant)
            return
        if packet.topic == kanban_live.TOPIC_GOAL_OP:   # Leitstern-Vorschlag eines Agenten: nur eigene (kanban_live)
            if kb_live is not None and packet.participant is not None and is_operator_agent(packet.participant):
                with contextlib.suppress(Exception):
                    kb_live.on_goal_packet(packet.participant, packet.data)
            return
        if packet.topic == "delta.goals":   # Ziele anlegen/ändern/zuordnen: nur der Konto-Inhaber (kanban_live)
            if kb_live is not None:
                with contextlib.suppress(Exception):
                    kb_live.on_goals_packet(packet.participant, packet.data)
            return
        if packet.topic == TOPIC_VOTE:
            # Klick vor participant_connected (Reconnect, Raum lucid-vivid-nova-Z3WT 06:39:38:
            # "vote ignoriert (kein Mensch)"): wie alle Pakete bis zum Beitritt halten (SenderGate)
            sender_gate.dispatch(dec_hub.on_vote, packet)
            return
        if packet.topic == TOPIC_ACK and is_operator_agent(packet.participant):
            # Zustell-Quittung einer Helfer-Antwort (Inhaber Karte 9): der Haupt-Agent meldet, dass
            # der Helfer sie über relay/next konsumiert hat; die Karte zeigt "beim Helfer angekommen".
            with contextlib.suppress(Exception):
                obj = json.loads(bytes(packet.data).decode("utf-8"))
                if isinstance(obj, dict):
                    snd = obj.get("sender")
                    ids = obj.get("ids")
                    if isinstance(snd, str) and isinstance(ids, list):
                        # Haupt-Agent quittiert eigene Karten (sender = eigene Identität, Team 06.11.)
                        dec_hub.on_ack(snd, ids[:ACK_IDS_MAX],
                                       op=getattr(packet.participant, "identity", None))
            return
        handler = routes.get(packet.topic)
        if handler is None:
            return
        sender_gate.dispatch(handler, packet)

    # Solo (solo.py): Deltas Session-TTS = Stimme des Lead-Agenten (opvoice.OperatorVoices.lead,
    # der erste im Call; ohne Wunsch Deltas eigene, Bug 19.10.); geht er, folgt sie dem nächsten
    # Agenten, ohne Agent bleibt sie. Weitere Agenten sprechen in ihrer eigenen Stimme
    # (Produktentscheidung 20.10.). Ohne Solo nur zurück auf Deltas Stimme, falls Solo im Call wieder aus ist.
    solo_voice: dict = {"cur": None}

    def _solo_lead(ops: list) -> str | None:
        lead = getattr(voices, "lead", None)
        if lead and any(p.identity == lead for p in ops):
            return lead
        return ops[0].identity if ops else None

    # vor dem Handler angekommene delta.voice nachspielen (Puffer oben, nach ctx.connect)
    early_voice_done[0] = True
    for _pk in early_voice:
        _on_voice_packet(_pk)
    early_voice.clear()

    def _solo_voice(ops: list) -> None:
        if voices is None or (not solo_mode.is_solo() and solo_voice["cur"] is None):
            return
        if solo_mode.is_solo():
            from . import deltavoice

            lead = _solo_lead(ops)
            want = solo_mode.call_voice(voices.voice_for(lead) if lead else None,
                                        solo_voice["cur"], voices.delta,
                                        pick=voices.delta if deltavoice.chosen() else None)
        else:
            want = voices.delta
        if solo_voice["cur"] is None and want == voices.delta:
            solo_voice["cur"] = want  # Start: Session spricht schon mit Deltas Stimme
            return
        try:
            solo_voice["cur"] = solo_mode.apply_voice(getattr(session, "tts", None), want, solo_voice["cur"])
        except Exception as e:  # noqa: BLE001  ohne Umstellung spricht Deltas Stimme weiter
            logger.warning("[solo] voice: %s", type(e).__name__)
            return
        logger.info("[solo] delta voice=%s", solo_voice["cur"])

    # Werksrolle (voicehook-Guide) automatisch aus, sobald ein externer Agent im Raum
    # ist, auch ohne Persona-Push; geht der letzte Agent, ist sie wieder an.
    people_prev: list = [None]
    people_prev_hidden: list = [False]

    # Identität -> zuletzt gesehener Operator-Name (Transkript-Sprecher nach Leave/Rejoin)
    op_names: dict[str, str] = {}

    # Takt-Vorgabe des Agenten (Join-Parameter status_every -> vh.status_every, Produktentscheidung 19.10.):
    # einmal je Operator, gilt nur, solange der Mensch im Regler nichts gewählt hat
    takt_vorgabe: set[str] = set()

    def _takt_vorgabe(ops: list) -> None:
        if handlers.takt_agent_every is None:
            return
        for p in ops:
            raw = (getattr(p, "attributes", None) or {}).get("vh.status_every")
            if raw is None or p.identity in takt_vorgabe:
                continue
            takt_vorgabe.add(p.identity)
            with contextlib.suppress(ValueError, TypeError):
                handlers.takt_agent_every(int(raw))

    def _push_human_state(*_args) -> None:  # noqa: ANN002
        """Mikro/Ton aus, weg (humanstate.py, Produktentscheidung 19.10. abends): Attribute der Menschen; "Delta hört nur zu"
        aus den Raum-Metadaten (auch bei room_metadata_changed)."""
        if handlers.on_human_state is None:
            return
        from .humans import is_human as _is_h
        from .humanstate import state_of

        hs = [p for p in ctx.room.remote_participants.values()
              if _is_h(getattr(p, "identity", "") or "", getattr(p, "kind", None),
                       dict(getattr(p, "attributes", None) or {}))]
        with contextlib.suppress(Exception):
            handlers.on_human_state(state_of(hs, getattr(ctx.room, "metadata", "") or ""))

    def _sync_role(*_args) -> None:  # noqa: ANN002
        ops = [p for p in ctx.room.remote_participants.values() if is_visible_operator(p)]
        for p in ops:
            operator_speaker(ctx.room, p.identity, op_names)
        _takt_vorgabe(ops)
        if voices is not None:
            voices.sync({p.identity: (getattr(p, "attributes", None) or {}).get("vh.voice") for p in ops})
            _solo_voice(ops)
            if not rt:  # Stimmwahl des Menschen (Attribut, deltavoice.ATTR): Start + Änderung
                from .humans import is_human as _is_h

                try:
                    solo_voice["cur"] = deltavoice.sync_from_people(
                        list(ctx.room.remote_participants.values()),
                        lambda q: _is_h(getattr(q, "identity", "") or "", getattr(q, "kind", None),
                                        dict(getattr(q, "attributes", None) or {})),
                        voices, getattr(session, "tts", None), solo_voice["cur"],
                        solo=solo_mode.is_solo(), agent=_solo_lead(ops))
                except Exception as e:  # noqa: BLE001  ohne Umstellung spricht die alte Stimme weiter
                    logger.warning("[voice-pick] sync: %s", type(e).__name__)
        asyncio.create_task(handlers.on_agent_presence(
            operator_agent_present(ctx.room), operator_agent_name(ctx.room),
            operator_user_name(ctx.room), operators=[p.identity for p in ops]))
        _push_human_state()
        # Teilnehmer-Awareness (participants.py): Liste ersetzen, Join/Leave als Kontext
        people = room_people(ctx.room)
        before, people_prev[0] = people_prev[0], people
        from .participants import watcher_hidden_present as _wh  # noqa: PLC0415

        hid = _wh(ctx.room)
        if before == people and hid == people_prev_hidden[0]:
            return
        people_prev_hidden[0] = hid
        events = diff_events(before, people) if before is not None else []
        from .participants import watcher_hidden_present  # noqa: PLC0415

        asyncio.create_task(handlers.on_participants(people, events, {"watcher": watcher_hidden_present(ctx.room)}))

    for _ev in ("participant_connected", "participant_disconnected", "participant_attributes_changed"):
        ctx.room.on(_ev, _sync_role)
    ctx.room.on("room_metadata_changed", _push_human_state)   # "Delta hört nur zu" (Raum-Metadaten)

    # vh.solo kommt später (Bug 18.10.): bestand der Raum schon, trägt der Server den Schlüssel
    # per UpdateRoomMetadata nach (server._sync_room_solo). Dann Modus, Anwesenheit, Stimme und
    # Prompt nachziehen; fehlt der Schlüssel, bleibt der Stand vom Job-Start. Live: die
    # System-Instruktion bleibt, der Join-Turn kommt neu (relay.on_agent_presence, _sync_role).
    def _solo_meta(*_args) -> None:  # noqa: ANN002
        if not solo_metadata_changed(getattr(ctx.room, "metadata", "") or "", live=rt,
                                     present=operator_agent_present(ctx.room)):
            return
        logger.info("[solo] room=%s solo=%s (Metadaten im Call)", ctx.room.name, solo_mode.is_solo())
        if rt:
            _sync_role()   # [System]-Turn: Ich-Form an bzw. aus
            return
        _solo_voice([p for p in ctx.room.remote_participants.values() if is_visible_operator(p)])
        if handlers.relang is not None:  # Instruktionen neu (Ich-Form bzw. dritte Person)
            asyncio.create_task(handlers.relang(call_lang.current(), confirm=False))

    ctx.room.on("room_metadata_changed", _solo_meta)

    # Call-Kontext auch für CLI-Operatoren (context.py, Produktentscheidung 10.10.): die CLI druckt jedes
    # operator.*-Topic mit `text` nach $D/out, ohne Release. Einmal je neuem Operator, nur an ihn.
    context_sent: set[str] = set()

    def _send_context(p, switch: bool = False) -> None:  # noqa: ANN001
        """switch=True: Sprachwechsel im Call (langswitch.py), neu senden ohne Join-Pflichten."""
        if not is_operator_agent(p) or (p.identity in context_sent and not switch):
            return
        context_sent.add(p.identity)
        from .context import block  # noqa: PLC0415

        b = block(lang=call_lang.current(), mode="live" if rt else "normal", surface="cli",
                  switch=switch)
        payload = json.dumps({"text": f"{b['instructions']} Rules: {b['rules']}", "context": b},
                             ensure_ascii=False).encode()

        async def _pub() -> None:
            with contextlib.suppress(Exception):
                await ctx.room.local_participant.publish_data(
                    payload=payload, topic="operator.context", reliable=True,
                    destination_identities=[p.identity])
        asyncio.create_task(_pub())

    ctx.room.on("participant_connected", _send_context)
    for _p in list(ctx.room.remote_participants.values()):
        _send_context(_p)
    ctx.room.on("participant_connected", sender_gate.on_connected)  # nach _sync_role: Stimme steht

    def _board_replay(p) -> None:  # noqa: ANN001
        if is_operator_agent(p):
            # derselbe Operator wieder da (Bridge nach HTTP-Neustart): Stand gilt wieder,
            # verpasste Entscheidungen nachschicken
            board_cache.back(p.identity)
            dec_hub.on_operator_connected(p.identity)
            return
        if is_human(p):
            asyncio.create_task(board_cache.replay_to(ctx.room, p.identity))
            asyncio.create_task(dec_hub.replay_to(p.identity))
            if handlers.takt_publish is not None:  # Regler "Delta gibt Statusupdates:"
                asyncio.create_task(handlers.takt_publish([p.identity]))
            asyncio.create_task(_lang_publish([p.identity]))  # Stand der Call-Sprache

    def _board_forget(p) -> None:  # noqa: ANN001
        # Unabhängig von den Attributen (beim Gehen evtl. schon leer): nie das Board eines
        # gegangenen Operators erneut ausspielen (FHQL 10.10.)
        board_cache.forget(getattr(p, "identity", None))
        # Verbindungsabbruch oder Ende: beantwortete Karten ausblenden; offene folgen der
        # Verwaisten-Regel (ein terminales Ende kommt als operator.leave)
        dec_hub.on_operator_left(getattr(p, "identity", None), terminal=False)

    ctx.room.on("participant_connected", _board_replay)
    ctx.room.on("participant_disconnected", _board_forget)
    if kb_live is not None:
        ctx.room.on("participant_connected", kb_live.on_join)    # Invariante, verwaist, Replay
        ctx.room.on("participant_disconnected", kb_live.on_leave)
    if kb_on_peer is not None:   # Gast kam/ging: Delta sieht sofort nur noch Anzahlen bzw. wieder alles
        ctx.room.on("participant_connected", kb_on_peer)
        ctx.room.on("participant_disconnected", kb_on_peer)
        ctx.room.on("participant_attributes_changed", kb_on_peer)
    _sync_role()  # wer beim Start schon da ist (Teilnehmerliste, Stimmen)
    if handlers.takt_publish is not None:
        # Regler-Stand an alle Menschen, die schon da sind: ihr Browser schickt darauf die
        # gemerkte Stufe (localStorage), egal wer zuerst im Raum war
        asyncio.create_task(handlers.takt_publish(human_identities(ctx.room)))

    # Lebenszeichen (operator.alive, alive.py): bleibt es > 20 s aus, sagt Delta statt
    # Wartesätzen "<Name> ist gerade nicht erreichbar." Takt prüft auch ohne Paket.
    async def _reach_tick() -> None:
        while True:
            await asyncio.sleep(REACH_TICK_S)
            try:
                await handlers.check_reach()
            except Exception as e:  # noqa: BLE001
                logger.warning("[operator.alive] check: %s", e)

    reach_task = asyncio.create_task(_reach_tick())

    async def _decide_tick() -> None:  # Änderungsfenster (10 s) der Entscheidungen schließen
        while True:
            await asyncio.sleep(1.0)
            with contextlib.suppress(Exception):
                dec_hub.tick()
            with contextlib.suppress(Exception):
                fixes = board_cache.sweep()   # ttl_s je Board-Eintrag abgelaufen (Board-Hygiene)
                if fixes:
                    await _publish_board_fixes(fixes)
            with contextlib.suppress(Exception):
                agenda.tick()
            if kb_ann is not None:   # Kanban-Übergänge nur in echter Redepause (idle_busy), keine Uhr
                with contextlib.suppress(Exception):
                    kb_ann.pump()
            if qnet is not None:
                with contextlib.suppress(Exception):
                    qnet.tick()

    decide_task = asyncio.create_task(_decide_tick())

    # Status-Takt (statustakt.py, nur Normal): Frage nach dem Takt + Ansagen in Pausen
    from .statustakt import POLL_S as TAKT_POLL_S

    async def _takt_tick() -> None:
        while True:
            await asyncio.sleep(TAKT_POLL_S)
            try:
                if handlers.status_takt_tick is not None:
                    handlers.status_takt_tick()
            except Exception as e:  # noqa: BLE001
                logger.warning("[status-takt] tick: %s", e)

    takt_task = None if rt else asyncio.create_task(_takt_tick())

    # Stiller Kontext (awareness.py, Produktentscheidung 21.10.): Vorgemerktes nach einer Generation setzen,
    # spätestens alle CONTEXT_SYNC_S nachziehen; nie generate_reply, nie unterbrechen. Beide Modi.
    async def _ctx_tick() -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                if handlers.context_tick is not None:
                    handlers.context_tick()
            except Exception as e:  # noqa: BLE001
                logger.warning("[context] tick: %s", type(e).__name__)

    ctx_task = asyncio.create_task(_ctx_tick())

    ledger_wake = asyncio.Event()
    ledger_open_seen: dict[str, int] = {}   # offene Entscheidungen je Agent beim letzten Takt

    def _ledger_questions(op: str) -> list[tuple[str, float]]:
        """Offene question_check-Rückfragen an diesen Agenten selbst (nicht an Helfer), unbeantwortet."""
        if qnet is None:
            return []
        mono, wall = time.monotonic(), time.time()
        return [(p.id, wall - (mono - p.created)) for p in list(qnet.pending.values())
                if p.op == op and p.sender is None and p.state == "asked"]

    async def _ledger_tick() -> None:
        """Buchhaltung je Agent (ledger.py, SS2kwgDK): vollständiger Stand nur an diesen Agenten, bei Änderung;
        sofort neu nach say/tell/decide/Board (Review #957 F5), sonst alle LEDGER_TICK_S."""
        from . import ledger as ledger_mod  # noqa: PLC0415

        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ledger_wake.wait(), timeout=LEDGER_TICK_S)
            ledger_wake.clear()
            try:
                led = getattr(agent, "operator_ledger", None)
                if led is None:
                    continue
                if led.on_change is None:
                    led.on_change = ledger_wake.set
                present = {p.identity for p in ctx.room.remote_participants.values() if is_operator_agent(p)}
                for op in list(led.books):
                    if op not in present:
                        led.left(op)
                        ledger_open_seen.pop(op, None)
                for op in present:
                    led.joined(op)
                    qs = _ledger_questions(op)
                    n_open = len(dec_hub.board.open_items(op=op))
                    if n_open > ledger_open_seen.get(op, 0):   # neue Entscheidung dieses Agenten (F1/F7)
                        led.decided(op, [q for q, _t in qs if q not in led.books[op].closed])
                    ledger_open_seen[op] = n_open
                    pkt = led.packet(op, n_open, qs)
                    if led.due(op, pkt):
                        await ctx.room.local_participant.publish_data(
                            payload=json.dumps(pkt, ensure_ascii=False).encode(), topic=ledger_mod.TOPIC,
                            reliable=True, destination_identities=[op])
                        logger.info("[ledger] an=%s luecken=%d arten=%s", op, len(pkt["items"]),
                                    ",".join(sorted({i["kind"] for i in pkt["items"]})) or "-")
                    to = ledger_mod.owner_humans(ctx.room.remote_participants.values())
                    counts = ledger_mod.counts_due(led, op, pkt, to)
                    if counts is not None:   # Anzahl offener Posten an die Seite, nur an den Besitzer (Vertrag ein Agent)
                        await ctx.room.local_participant.publish_data(
                            payload=json.dumps(counts).encode(), topic=ledger_mod.COUNTS_TOPIC,
                            reliable=True, destination_identities=to)
                        logger.info("[ledger] zahlen an=besitzer n=%d empfaenger=%d", counts["n"], len(to))
            except Exception as e:  # noqa: BLE001
                logger.warning("[ledger] tick: %s", type(e).__name__)

    ledger_task = asyncio.create_task(_ledger_tick())
    # Besitzer lädt die Seite neu (gleiche identity): Zahlen neu schicken (Review #1000 B1)
    ctx.room.on("participant_connected", lambda p: _ledger_owner_connected(p))

    def _ledger_owner_connected(p: Any) -> None:
        from . import ledger as ledger_mod  # noqa: PLC0415

        try:
            ledger_mod.on_owner_connected(getattr(agent, "operator_ledger", None), p)
        except Exception as e:  # noqa: BLE001  nie still (Review #1000)
            logger.warning("[ledger] besitzer verbunden fehler=%s", type(e).__name__)

    async def _stop_reach() -> None:
        ledger_task.cancel()
        reach_task.cancel()
        decide_task.cancel()
        if takt_task is not None:
            takt_task.cancel()
        ctx_task.cancel()

    add_cb = getattr(ctx, "add_shutdown_callback", None)  # Testattrappen haben es nicht
    if add_cb is not None:
        add_cb(_stop_reach)

    # Nutzer-Transkript auf `transcript` (v3 parity, PR-12), seit 06.10.2026 als Segmente:
    # {role:"user", text, id, t, final, speaker?}. id ist stabil von der ersten
    # Zwischenfassung bis zum final eines Segments (Live: Geminis Turn, Normal: Deepgram-
    # Segment), danach nie wieder vergeben; t = Sprechbeginn (VAD, Serverzeit, Sekunden),
    # nicht der Eingang der Transkription: Gemini liefert das finale Nutzer-Transkript erst
    # nach Deltas Antwort, die UI sortiert nach t. Zwischenfassungen (final:false) nur an
    # Menschen (destination_identities), Operator-Agenten bekommen wie bisher nur Finals.
    # Live zusätzlich (live.OperatorUserTurns): Geminis Final kommt erst nach Deltas ganzer
    # Antwort; Operatoren bekommen den Nutzer-Turn deshalb schon, sobald Delta antwortet
    # (final:true, nur an Nicht-Menschen), das spätere Final dann nur an Menschen plus
    # einen etwaigen Rest an Operatoren. Normal-Modus unverändert.
    tseg = TranscriptSegments(hold_turn=not rt)
    ops_turns = None
    # Normal-Modus (Produktentscheidung 17.10.): Deepgram-Finals kommen mitten im Turn (endpointing 25 ms),
    # Operatoren bekamen jedes Fragment einzeln. Jetzt gesammelt und erst am livekit-Turn-Ende
    # (on_user_turn_completed -> agent.operator_user_turn) als EINE Nachricht; Menschen sehen
    # die Segmente wie bisher. Kommt ein Final erst nach dem Turn-Ende, geht es spätestens
    # nach OPS_TURN_SAFETY_S raus.
    ops_buf = None if rt else OperatorTurnBuffer()
    ops_buf_timer: list = [None]
    ops_buf_speaking: list = [False]
    turn_speaker: list = [None]   # Teilnehmer bei Sprechbeginn (speaker_owner, #928)
    ops_turn_owner: dict[tuple[str, str], bool] = {}   # (Empfänger, Turn-id) -> gesendetes speaker_owner (#928)
    ops_state: dict = {"timer": None, "msg": None}
    ops_reactions = OperatorReactions()
    if rt:
        from .live import OperatorUserTurns

        ops_turns = OperatorUserTurns()

    from . import addressing as _addressing
    from . import solo_wake as _solo_wake

    _addressing.CONTEXT.reset()  # Folge-Kontext je Call (ein Job = ein Prozess)
    # Der einzige Agent im Call bekommt jeden fertigen Satz (solo_wake.py, Schalter VOICEHOOK_SOLO_AGENT_WAKE)
    solo = _solo_wake.SoloWake()
    solo_handed: dict[str, int] = {}   # Turn-id -> Zähler der Abgaben von Delta beim Vormerken (Hinweis an den Agenten)
    solo_timer: list = [None]
    solo_guests: set[str] = set()   # per pick_main als Gast gewählt (Raum ohne Inhaber, #1133)

    def _solo_counts() -> tuple[int, int]:
        return int(getattr(agent, "route_sent", 0) or 0), int(getattr(agent, "reply_dropped_total", 0) or 0)

    def _solo_routed() -> frozenset[tuple]:
        """(Turn-Nummer, Ziel, Helfer) je gelungener Weitergabe von Delta (solo_wake.note_route, relay.route_to)."""
        return frozenset(getattr(agent, "route_ok_seqs", None) or ())

    def _solo_skipped(before: int) -> None:
        if solo.skipped_routed > before:   # je Turn sichtbar (Review #1063), Summe getrennt (D8)
            logger.info("[solo-wake] nicht gesendet grund=delta_gab_weiter delta_route_dieser_turn=1 "
                        "delta_gab_weiter_summe=%d", solo.skipped_routed)

    def _solo_send(res: dict | None) -> None:
        if res is None:
            return
        r = _addressing.roster(ctx.room.remote_participants.values())
        label = r["agents"].get(res["ident"])
        if not label:   # Agent ist inzwischen gegangen: nichts zu wecken, sichtbar im Log
            logger.info("[solo-wake] nicht gesendet grund=agent_weg q_len=%d", len(res["text"]))
            return
        gast = res["ident"] in solo_guests
        ds_now = getattr(getattr(agent, "delta_stream", None), "handed_to_agent", 0) or 0
        handed = ds_now > solo_handed.pop(res["id"], ds_now)   # Delta hat sich bei diesem Turn zurückgehalten
        payload = _solo_wake.payload(res, label, call_lang.is_en(), handed=handed)
        if gast:   # Auflage #1133: sichtbar, dass ein Gast den Satz bekam
            payload["addressed_to"] = [f"{label} (Gast)"]
            payload["solo_wake"] = {**dict(payload.get("solo_wake") or {}), "gast": True}
        # delta_route_dieser_turn: nur dieser Turn (gesendet wird nur ohne Weitergabe, also 0); die Summen getrennt
        logger.info("[solo-wake] an=%s q_len=%d delta_gesagt=%d delta_verworfen=%d gewartet_s=%.1f "
                    "delta_route_dieser_turn=%d gesendet_summe=%d delta_gab_weiter_summe=%d",
                    "gast" if gast else "agent", len(res["text"]), len(res["delta_said"]), res["delta_dropped"],
                    res["waited_s"], int(solo.last_routed), solo.sent, solo.skipped_routed)

        async def _go() -> None:
            try:
                await ctx.room.local_participant.publish_data(
                    payload=json.dumps(payload, ensure_ascii=False).encode(), topic="transcript",
                    reliable=True, destination_identities=[res["ident"]])
            except Exception as e:  # noqa: BLE001
                logger.warning("[solo-wake] senden fehlgeschlagen: %s", type(e).__name__)
        asyncio.create_task(_go())

    def _solo_check() -> None:
        solo_timer[0] = None
        routes, dropped = _solo_counts()
        before = solo.skipped_routed
        _solo_send(solo.take(routes=routes, dropped=dropped, now=time.time(), routed=_solo_routed()))
        _solo_skipped(before)
        _solo_arm()

    def _solo_arm() -> None:
        if solo_timer[0] is not None:
            solo_timer[0].cancel()
            solo_timer[0] = None
        due = solo.due_in(time.time())
        if due is not None:
            solo_timer[0] = asyncio.get_running_loop().call_later(max(due, 0.05), _solo_check)


    def _solo_begin(merged: dict, sent_texts: list[str], seqs: frozenset[int] | None = None) -> None:
        """Am Turn-Ende: ging der Turn nur an Delta (Knotenpunkt, niemand genannt) und ist genau ein eigener
        Agent im Raum, wird er für diesen Agenten vorgemerkt. Kein Urteil über den Inhalt."""
        if not (_solo_wake.flag_on() and _addressing._delta_hub_on()):
            return
        text = str(merged.get("text") or "")
        # Die Anrede wurde beim Senden bestimmt, am gesendeten Text: bei einer Ergänzung ist das voriger Turn
        # plus dieser. Der Agent bekommt hier nur den neuen Teil; den vorigen hat er schon.
        res = next((r for r in (_addressing.CONTEXT.recall(f"{merged.get('id')}|{t}") for t in sent_texts)
                    if r is not None), None)
        if res is None:
            logger.info("[solo-wake] nicht gesendet grund=anrede_unbekannt q_len=%d", len(text))   # nie still
            return
        if res.get("to_kind") or res.get("ids") or res.get("by") != "delta":
            return   # beim Namen genannt, an einen Helfer oder an einen Menschen: der bisherige Weg gilt
        # dieselbe Prüfung wie bei Deltas Weitergabe (relay.target_is_owner): das vom Server signierte
        # Teilnehmer-Attribut vh.owner_agent. Wer eine Weitergabe mit Gesprächsinhalt bekäme, bekommt auch das.
        # Der Anrufer-Agent eines Raums ohne Konto bekommt Weitergaben wie ein eigener, also auch das hier.
        from .deltaroute import gets_routes as _route_owner  # noqa: PLC0415

        parts = list(ctx.room.remote_participants.values())
        is_own = lambda p: _route_owner(dict(getattr(p, "attributes", None) or {}))  # noqa: E731
        # Produktentscheidung 09.12.: kein Satz ohne Namen bleibt liegen; ohne eigenen Agenten geht er an einen Gast
        # (solo_wake.pick_main). Ausgeblendeter Hausmeister zählt nie (Auflage #1128).
        try:   # Auflage #1133: Gäste nur in Räumen ohne Inhaber-Konto; im Zweifel kein Gast
            from .billing import db as _bdb  # noqa: PLC0415

            no_owner = not _bdb.room_creator(ctx.room.name)
        except Exception as e:  # noqa: BLE001
            logger.warning("[solo-wake] Inhaber unbekannt: %s", type(e).__name__)
            no_owner = False
        ident, why = _solo_wake.pick_main(
            parts, is_visible_operator, is_own, allow_guest=no_owner,
            spoke_at=getattr(agent, "op_spoke_at", None), work_at=getattr(agent, "op_work_at", None),
            now=(agent.op_now() if callable(getattr(agent, "op_now", None)) else None))
        if ident is None:
            logger.info("[solo-wake] nicht gesendet grund=%s q_len=%d", why, len(text))   # nie still
            return
        if why == "gast":
            solo_guests.add(ident)
            logger.info("[solo-wake] ohne eigenen Agenten, Raum ohne Inhaber: an Gast")
        routes, dropped = _solo_counts()
        solo_handed[str(merged.get("id") or "")] = getattr(getattr(agent, "delta_stream", None), "handed_to_agent", 0) or 0
        before = solo.skipped_routed
        _solo_send(solo.begin(turn_id=str(merged.get("id") or ""), text=text, ident=ident, routes=routes,
                              dropped=dropped, now=time.time(), speaker_owner=merged.get("speaker_owner") is True,
                              speaking=getattr(session, "agent_state", None) == "speaking",
                              seqs=seqs, routed=_solo_routed()))
        _solo_skipped(before)   # ein noch offener älterer Turn, den Delta weitergereicht hatte
        _solo_arm()

    def _address_fields(obj: dict, kw: dict) -> dict:
        """Nutzer-Final an Agenten (Produktentscheidung 20.10.): Adressat EINMAL hier bestimmen
        (addressing.resolve, Name/STT-Variante, Erwähnung, Folge-Kontext, sonst alle) und in
        die Nachricht schreiben; jede Bridge-Session liest daraus addressed_to_you."""
        if obj.get("role") != "user" or not obj.get("final") or "addressed_ids" in obj:
            return obj
        ops = operator_identities(ctx.room)
        dest = kw.get("destination_identities")
        if not ops or (dest is not None and not set(dest) & set(ops)):
            return obj
        text = str(obj.get("text") or "")
        key = f"{obj.get('id')}|{text}"
        res = _addressing.CONTEXT.recall(key)
        # gehaltene Zeile: nur der neue Teil bestimmt die Anrede (GVFBY8HM), sonst weckt ein früher
        # genannter Name bei jedem weiteren Stück erneut
        part = text if res is not None else _addressing.CONTEXT.fresh_part(str(obj.get("id") or ""), text)
        if res is None:
            res = _helper_fields(part) or _update_helper_fields(part)
            if res is not None:
                res["fresh"], res["continued"] = part, part != text
                _addressing.CONTEXT.remember(key, res)
        if res is not None and res.get("to_kind"):
            return {**obj, **{k: v for k, v in res.items() if k != "helpers"},
                    **_addressing.wake_fields(res), **_seg_fields(obj, res)}
        if res is None:
            from .delta_turn import routed_to_agent

            r = _addressing.roster(ctx.room.remote_participants.values())
            routed = False
            with contextlib.suppress(Exception):
                routed = routed_to_agent(part)
            res = _addressing.resolve(part, r["agents"], r["humans"], routed=routed)
            res["routed"] = routed and bool(res["ids"])
            res["fresh"], res["continued"] = part, part != text
            if res["ids"]:   # Satz geht per Anrede an diese Agenten: echte Zustellung (claimcheck)
                from .claimcheck import note_handed  # noqa: PLC0415

                for n in res.get("to") or ():
                    if str(n).casefold() != "delta":
                        note_handed(str(n))
            _addressing.CONTEXT.remember(key, res)
            logger.info("[address] by=%s agents=%d delta=%s wake=%s", res["by"], len(res["ids"]), res["delta"],
                        _addressing.wake_fields(res)["wake"]["scope"])
        return {**obj, "addressed_ids": res["ids"], "addressed_to": res["to"],
                "addressed_by": res["by"], **({"routed_by_delta": True} if res.get("routed") else {}),
                **_addressing.wake_fields(res), **_seg_fields(obj, res)}

    def _seg_fields(obj: dict, res: dict) -> dict:
        """Gehaltene Zeile (Team 09.11., CLI fix/user-fortsetzung): seg = Zeilen-id, fresh = nur der
        neue Teil, continued = dieselbe Zeile mit gewachsenem Text. text bleibt voll (alte CLIs)."""
        seg = str(obj.get("id") or "")
        if not seg:
            return {}
        return {"seg": seg, "fresh": str(res.get("fresh", obj.get("text") or "")),
                "continued": bool(res.get("continued"))}

    def _helper_fields(text: str) -> dict | None:
        """An einen Helfer adressiert (Produktentscheidung 21.10., relay.helper_target): kein Agent ist
        gemeint (addressed_ids leer, addressed_by helper); to/to_kind/to_key/to_op sagen der
        Bridge-Session bzw. CLI, in welche Relay-Inbox der Satz gehört. Mehrdeutig:
        to_kind helper_ambiguous, niemand handelt (Delta fragt nach). Sonst None."""
        fn = getattr(agent, "operator_helper_target", None)
        ht = {}
        if callable(fn):
            with contextlib.suppress(Exception):
                ht = fn(text) or {}
        if ht.get("helper"):
            h = ht["helper"]
            logger.info("[address] by=helper agents=0 delta=False helpers=%d to=%s",
                        ht.get("helpers", 0), _addressing.target_hash(h["name"]))
            return {"addressed_ids": [], "addressed_to": [h["name"]], "addressed_by": "helper",
                    "to": [h["name"]], "to_kind": "helper", "to_key": h["key"],
                    **({"to_op": h["op"]} if h.get("op") else {})}
        if ht.get("helper_ambiguous"):
            logger.info("[address] by=helper_ambiguous agents=0 delta=False helpers=%d",
                        ht.get("helpers", 0))
            return {"addressed_ids": [], "addressed_to": list(ht["helper_ambiguous"]),
                    "addressed_by": "helper_ambiguous", "to": [], "to_kind": "helper_ambiguous"}
        return None

    def _update_helper_fields(text: str) -> dict | None:
        """Update-Bitte zu einem Helfer bzw. "weitergeben an <Helfer>" (relay.update_route,
        updateask.py, Live-Bug 21.10.): wie eine Anrede an den Helfer (to_kind helper), der
        Router bekommt den Satz als Info; Delta antwortet trotzdem selbst aus dem Board."""
        fn = getattr(agent, "operator_update_route", None)
        h = None
        if callable(fn):
            with contextlib.suppress(Exception):
                h = fn(text)
        if not h:
            return None
        logger.info("[address] by=helper (update) agents=0 delta=False to=%s", _addressing.target_hash(h["name"]))
        return {"addressed_ids": [], "addressed_to": [h["name"]], "addressed_by": "helper",
                "to": [h["name"]], "to_kind": "helper", "to_key": h["key"],
                **({"to_op": h["op"]} if h.get("op") else {})}

    def _publish_transcript(obj: dict, kw: dict) -> None:
        obj = _address_fields(obj, kw)
        payload = json.dumps(obj).encode()

        async def _send() -> None:
            try:
                await ctx.room.local_participant.publish_data(payload=payload, topic="transcript", **kw)
            except Exception as e:  # noqa: BLE001
                logger.warning("[user-transcript publish] %s", e)
        asyncio.create_task(_send())

    def _ops_flush() -> None:
        ops_state["timer"] = None
        ops = operator_identities(ctx.room)
        if ops_turns is None or not ops or ops_state["msg"] is None:
            return  # ohne Operator nichts vorziehen, das Final geht dann wie bisher an alle
        got = ops_turns.take()
        if got is None:
            _ops_arm()
            return
        seg, text = got
        logger.info("[live-user-turn] an Operatoren bei Antwortbeginn (%d Zeichen, vor Geminis Final)",
                    len(text))
        _publish_transcript({**ops_state["msg"], "id": seg, "text": text, "final": True},
                            {"destination_identities": ops})

    def _ops_arm() -> None:
        if ops_turns is None:
            return
        if ops_state["timer"] is not None:
            ops_state["timer"].cancel()
            ops_state["timer"] = None
        due = ops_turns.due()
        if due is not None:
            ops_state["timer"] = asyncio.get_running_loop().call_later(due, _ops_flush)

    def _ops_turn_flush() -> None:
        tseg.user_turn_end()  # Mitschrift: nächstes Sprechen = neue Zeile
        if ops_buf_timer[0] is not None:
            ops_buf_timer[0].cancel()
            ops_buf_timer[0] = None
        merged = ops_buf.take() if ops_buf is not None else None
        ops = operator_identities(ctx.room)
        if merged is None or not ops:
            return
        parts = merged.pop("_parts")
        seqs = merged.pop("_seqs", None)   # Turn-Nummern der Fragmente, nur für _solo_begin, nie ins Paket
        # Ergänzung statt neues Anliegen: Operatoren, die auf den vorigen Turn noch nicht
        # reagiert haben, bekommen `continues` (id des vorigen) und den ganzen Turn bisher.
        fresh: list[str] = []
        cont: dict[tuple[str, str], list[str]] = {}
        for ident in ops:
            prev = ops_reactions.pending(ident)
            if prev is None or prev[0] == merged.get("id"):
                fresh.append(ident)
            else:
                cont.setdefault(prev, []).append(ident)
        logger.info("[user-turn] an Operatoren am Turn-Ende (%d Fragmente, %d Zeichen)%s",
                    parts, len(merged["text"]), " continues=1" if cont else "")
        mid, m_own = str(merged.get("id") or ""), merged.get("speaker_owner") is True
        sent_texts: list[str] = []   # für solo_wake: unter welchem Text die Anrede bestimmt wurde
        if fresh:
            sent_texts.append(merged["text"])
            _publish_transcript(dict(merged), {"destination_identities": fresh})
            for ident in fresh:
                ops_reactions.sent(ident, mid, merged["text"])
                ops_turn_owner[(ident, mid)] = m_own
        for (prev_id, prev_text), idents in cont.items():
            full = f"{prev_text} {merged['text']}".strip()
            # Review #928: Ergänzung zählt als Besitzer nur, wenn der neue Turn UND das zuvor an genau
            # diesen Empfänger GESENDETE vom Besitzer kamen (sonst würde Gast-Text der Kette Besitzer-Text).
            own = m_own and all(ops_turn_owner.get((i, prev_id), False) for i in idents)
            sent_texts.append(full)
            _publish_transcript({**merged, "text": full, "continues": prev_id, "speaker_owner": own},
                                {"destination_identities": idents})
            for i in idents:
                ops_reactions.sent(i, mid, full)
                ops_turn_owner[(i, mid)] = own
        _solo_begin(merged, sent_texts, seqs)
        while len(ops_turn_owner) > 256:
            ops_turn_owner.pop(next(iter(ops_turn_owner)))
            for ident in idents:
                ops_reactions.sent(ident, str(merged.get("id") or ""), full)

    def _ops_turn_arm() -> None:
        """Sicherheitsnetz je letztem Final (nachgerückte Finals ohne weiteres Turn-Ende)."""
        if ops_buf_timer[0] is not None:
            ops_buf_timer[0].cancel()
        ops_buf_timer[0] = asyncio.get_running_loop().call_later(OPS_TURN_SAFETY_S, _ops_turn_safety)

    def _ops_turn_safety() -> None:
        ops_buf_timer[0] = None
        since = tseg.held_since if tseg.held_since is not None else (ops_buf.since if ops_buf is not None else None)
        if ops_buf_speaking[0] and since is not None and time.monotonic() - since < OPS_TURN_HARD_S:
            _ops_turn_arm()  # spricht noch: das Turn-Ende kommt
            return
        _ops_turn_flush()

    if ops_buf is not None:
        agent.operator_user_turn = _ops_turn_flush

    # Delta-Strom (deltastream.py, Produktentscheidung 28.10.): Update je Deepgram-Final und VAD-Stille-Beginn,
    # Delta entscheidet je Update; der Turn geht an die Operatoren, sobald er zu ist.
    from . import deltastream as _dstream

    def _stt_flush() -> bool:
        """Finalize auf dem Deepgram-Strom (relay._gated_stt); False = kein Strom mit Filter."""
        fin = getattr(agent, "stt_finalize", None)
        fn = fin.get("flush") if isinstance(fin, dict) else None
        if fn is None:
            return False
        fn()
        return True

    dstream = None
    if not rt and _dstream.enabled():
        from .llm import model_name as _delta_model

        dstream = _dstream.DeltaStream(
            # v5: das Final ist beim Commit schon da (Finalize beim VAD-Ende); livekits 2 s
            # Nachwarten auf ein weiteres Final entfällt (v5mode, Messung eot=3259 ms). Ohne offenes
            # Interim nur kurz nachwarten (D1 09.12.: sonst jedes Mal die vollen 0,6 s)
            commit=((lambda: session.commit_user_turn(transcript_timeout=_v5mode.commit_timeout_s(
                        interim_pending=bool(getattr(dstream, "commit_has_interim", True)))))
                    if v5 else (lambda: session.commit_user_turn())),
            redecide=lambda: _solo_wake.with_reply_seq(   # Turn-Nummer für route_to/solo_wake (ein Agent #1168)
                agent, lambda: session.generate_reply(instructions=_dstream.REDECIDE)),
            agent_speaking=lambda: (getattr(session, "agent_state", None) == "speaking"
                                    or bool(getattr(agent, "operator_say_current", lambda: False)())),
            on_close=_ops_turn_flush if ops_buf is not None else None,
            model=_delta_model, flush=_stt_flush,
            router_ack=lambda: call_lang.pick("Ich gebe das an den Router weiter.", "I'll pass that on to the router."))
        agent.delta_stream = dstream
        # Zurückhaltung (zurueckhaltung.py): Prüfung und Vermerk leben im Relay (testbar), hier nur angeschlossen
        dstream.defer = getattr(agent, "delta_defer_check", None)
        dstream.defer_commit = getattr(agent, "delta_defer_commit", None)
        # Vorstart (vorstart.py): LLM-Anfrage bei Beginn der Stille vorziehen; Commit und Ton bleiben, wo sie sind.
        # Der wartende Text kommt aus livekit selbst (genau der Text, den der Commit gleich nimmt; 1.8.11 gepinnt)
        from . import vorstart as _vorstart

        agent.vorstart = _vorstart.Vorstart()
        agent.pending_user_text = lambda: getattr(getattr(getattr(session, "_activity", None),
                                                          "_audio_recognition", None), "_audio_transcript", None)
        dstream.vorstart_fn = getattr(agent, "delta_prefetch", None)
        dstream.vorstart_drop = agent.vorstart.drop

    # Minutenzeile je Raum (minutelog.py, Team 07.12.): nur Zähler, keine Verhaltensänderung
    from .minutelog import PERIOD_S as _minute_s
    from .minutelog import MinuteLog

    minute = MinuteLog()
    if dstream is not None:
        dstream.on_flag = minute.flag

    def _minute_flush() -> None:
        with contextlib.suppress(Exception):
            minute.flush(agent=bool(operator_identities(ctx.room)))

    async def _minute_loop() -> None:
        while True:
            await asyncio.sleep(_minute_s)
            _minute_flush()

    minute_task = asyncio.create_task(_minute_loop())
    if getattr(ctx, "add_shutdown_callback", None) is not None:
        async def _minute_stop(*_a: Any) -> None:
            minute_task.cancel()
            _minute_flush()   # angebrochene letzte Minute

        ctx.add_shutdown_callback(_minute_stop)

    @session.on("user_state_changed")
    def _on_user_state_t(ev) -> None:  # noqa: ANN001
        ops_buf_speaking[0] = getattr(ev, "new_state", None) == "speaking"
        if ops_buf_speaking[0]:   # Sprecher bei Sprechbeginn festhalten (Review #928: Relink mitten im Satz)
            turn_speaker[0] = getattr(getattr(session, "_room_io", None), "linked_participant", None)
        if dstream is not None:
            # "listening": created_at ist das echte Sprechende (livekit datiert um die VAD-Stille zurück)
            dstream.on_user_state(speaking=ops_buf_speaking[0],
                                  ended_at=None if ops_buf_speaking[0] else getattr(ev, "created_at", None))
        agenda.activity(user=ops_buf_speaking[0])
        if ops_buf_speaking[0]:
            tseg.user_speaking(getattr(ev, "created_at", None) or time.time())
        if ops_turns is not None:
            ops_turns.user_speaking(getattr(ev, "new_state", None) == "speaking")
            _ops_arm()

    @session.on("agent_state_changed")
    def _on_agent_state_ops(ev) -> None:  # noqa: ANN001
        agenda.activity(agent=getattr(ev, "new_state", None) == "speaking")
        if getattr(ev, "old_state", None) == "speaking" and getattr(ev, "new_state", None) == "listening":
            kb_turn.clear()   # Turn vorbei: Wortlaut-Puffer leeren (kanban-konto.md 26)
        if dstream is not None:
            dstream.on_agent_state(speaking=getattr(ev, "new_state", None) == "speaking")
        if getattr(ev, "old_state", None) == "speaking" and getattr(ev, "new_state", None) != "speaking":
            ops_reactions.spoken()   # gesprochene Antwort beendet die Ergänzung (Live 10.11.)
        if solo.pending:
            solo.agent_state(speaking=getattr(ev, "new_state", None) == "speaking", now=time.time())
            _solo_arm()
        if ops_turns is not None:
            ops_turns.agent_speaking(getattr(ev, "new_state", None) == "speaking")
            _ops_arm()

    @session.on("user_input_transcribed")
    def _on_user_transcript(ev) -> None:  # noqa: ANN001
        if rt and vocab_state["fix"]:  # Live: Geminis Transkript korrigieren (Normal: im stt_node)
            fix_transcript_event(ev, vocab_state["fix"])
        if handlers.on_user_transcript is not None:
            handlers.on_user_transcript(ev)  # Live: Operator-Queue wartet, solange er dran ist
        text = getattr(ev, "transcript", None) or getattr(ev, "text", "")
        is_final = getattr(ev, "is_final", True)
        if not text or not text.strip():
            return
        from .live import is_no_speech

        if is_no_speech(text):
            return
        if dstream is not None:   # nach den Filtern oben: nur echte Nutzertranskripte sind Updates
            dstream.on_transcript(final=bool(is_final), text=text)
        msg = {"role": "user", "text": text,
               **tseg.user(getattr(ev, "item_id", None), bool(is_final), text)}
        if is_final and v5_keeper:   # v5-Graph: fertige Nutzerzeile (nur im Speicher)
            try:
                v5_keeper[0].note("Person", str(msg.get("text") or text))
            except Exception as e:  # noqa: BLE001  nie den Transkript-Pfad stören, kein Inhalt im Log
                logger.warning("[v5graph] note: %s", type(e).__name__)
        if is_final:   # ganzer Turn bisher; Sprecher + Wortlaut nur im Speicher (voiceauth/decide_answer)
            _note_turn(str(msg.get("text") or text), msg.get("id"))
        who = user_speaker(ctx.room) or linked_human_speaker(ctx.room, session)
        if who:
            msg["speaker"] = who
        # Review #928 (4): true nur, wenn der Sprecher bei Sprechbeginn und der jetzt verknüpfte Teilnehmer
        # dieselbe Identität haben und BEIDE frisch (aus dem Raum gelesen) vh.owner tragen. Fail-closed.
        cur_p = getattr(getattr(session, "_room_io", None), "linked_participant", None)
        start_p = turn_speaker[0] if turn_speaker[0] is not None else cur_p
        sid, cid = getattr(start_p, "identity", None), getattr(cur_p, "identity", None)
        fresh = ctx.room.remote_participants.get(sid) if sid else None
        msg["speaker_owner"] = bool(sid and sid == cid and fresh is not None and speaker_owner(fresh)
                                    and speaker_owner(cur_p))
        if is_final:   # turn_speaker überschreibt erst der nächste Sprechbeginn (Review #928: kein Reset hier)
            agent.last_final_speaker_owner = msg["speaker_owner"]   # ask_agent (#928 Punkt 5)
            # "Delta, hör nur zu" / "du kannst wieder reden" (Karte XXXXXXXX): nur der Inhaber, signiert
            from .humanstate import listen_intent as _listen_intent  # noqa: PLC0415

            li = _listen_intent(str(msg.get("text") or text))
            if li:
                set_listen_only(fresh if msg["speaker_owner"] else None, li == "on", "stimme")
            # Wortlaut des letzten fertigen STT-Turns, nur im Speicher: einzige Quelle für die Weitergabe an
            # den Anrufer-Agenten im Raum mit Konto (relay.route_to), nie chat_ctx.
            agent.last_final_user_text = str(msg.get("text") or text)
            # Zähler der fertigen Turns der Person: "in diesem Turn schon weitergereicht" (relay.note_handoff)
            agent.user_turn_seq = int(getattr(agent, "user_turn_seq", 0) or 0) + 1
        if is_final:   # Verlauf für eigene Agenten (gehaltene Zeile: dieselbe id, ganze Fassung)
            call_tx.note(msg)
        # Zwischenfassungen, Takt-Umstellungen ("jede Minute", "Updates aus";
        # statustakt.py) und Panel-Befehle ("zeig das Statusboard"; uivoice.py) nur an
        # Menschen: die Umstellung ist Sache von Delta, der Agent bekommt sie nicht als Auftrag.
        takt_cmd = bool(is_final and (
            (handlers.is_takt_command is not None and handlers.is_takt_command(text))
            or (handlers.is_ui_command is not None and handlers.is_ui_command(text))))
        # Entscheidung per Sprache ("Daumen hoch für zwei"): wie die Takt-Umstellung nur an
        # Menschen, damit kein Agent geweckt wird; der Anleger bekommt operator.decision.
        # Live (Bug 20.10.): auch dort, der Worker entscheidet und bestätigt fest (_decision_live)
        # Agenda-Befehl ("wir gehen die Fragen durch"; agenda.py): Sache von Delta, nur an Menschen
        agenda_cmd = bool(is_final and agenda.is_command(text))
        if rt and is_final and agenda.handle(text):
            agenda_cmd = True
        # "Was ist Frage neun?" (Hub.lookup): Delta antwortet fest, kein Agent wird geweckt
        dec_cmd = bool(is_final and not agenda_cmd
                       and (dec_hub.is_voice_command(text) or dec_hub.is_lookup(text)))
        lang_cmd = bool(is_final and is_lang_command(text))   # Sprachwechsel ("sprich Deutsch"; langswitch.py)
        # Welche Weiche griff (Live-Bug 27.10. drift-swift-ivory-9B93: ein 54-Zeichen-Final kam nie beim
        # Router an, ohne Spur): nur Metadaten, nie der Text.
        route_why = ("takt_ui" if takt_cmd else "decide" if dec_cmd else "agenda" if agenda_cmd
                     else "lang" if lang_cmd else "")
        takt_cmd = takt_cmd or dec_cmd or agenda_cmd or lang_cmd
        if rt and is_final:
            _lang_voice_live(text)
        if rt and dec_cmd:
            _decision_live(text)
        kw = {} if is_final and not takt_cmd else {"destination_identities": human_identities(ctx.room)}
        if ops_turns is not None and not takt_cmd:
            if not is_final:
                ops_state["msg"] = msg
                ops_turns.interim(msg["id"], text)
                _ops_arm()
            else:
                early, rest = ops_turns.final(msg["id"], text)
                _ops_arm()
                if early:
                    # Operatoren haben den Turn schon: Final nur an Menschen, Rest an Operatoren
                    kw = {"destination_identities": human_identities(ctx.room)}
                    ops = operator_identities(ctx.room)
                    if rest and ops:
                        logger.info("[live-user-turn] Rest an Operatoren mit Geminis Final (%d Zeichen)",
                                    len(rest))
                        _publish_transcript({**msg, "text": rest}, {"destination_identities": ops})
        if ops_buf is not None and is_final:
            if not kw and operator_identities(ctx.room):
                # Operatoren erst am Turn-Ende (s. o.), die Menschen sofort; der Puffer bekommt
                # das Fragment, msg["text"] ist schon der ganze Turn bisher (Mitschrift)
                kw = {"destination_identities": human_identities(ctx.room)}
                ops_buf.add({**msg, "text": text}, seq=int(getattr(agent, "user_turn_seq", 0) or 0))
            _ops_turn_arm()  # Sicherheitsnetz auch ohne Operator: die Mitschrift-Zeile schließen
        if is_final:
            minute.final(ton_aus=bool(getattr(agent, "human_speaker_muted", False)))
            n_ops = len(operator_identities(ctx.room))
            logger.info("[user-route] final len=%d an=%s grund=%s ops=%d", len(text),
                        "menschen" if (takt_cmd or not n_ops) else "operatoren", route_why or "-", n_ops)
        if kw.get("destination_identities", True):
            _publish_transcript(msg, kw)
        if is_final and not takt_cmd:
            # Nachfrage nach dem Stand des Agenten -> operator.status_request (board.py)
            asyncio.create_task(handlers.on_user_text(text))

    # Laufende Kosten (beide Modi) -> Log + Topic `cost` für die Anzeige im Browser.
    # Gesendet wird der KUNDENPREIS in Euro (echte Kosten x Faktor + MwSt, dieselbe
    # Rechnung wie Wallet und Gratis-Topf: billing_pricing.charge_ueur je Ereignis).
    # Rohkosten in USD und ihre Basis nur in Admin-/Operator-Räumen (free_rooms exempt),
    # sonst wäre die Marge über den Datenkanal ablesbar (Produktentscheidung 01.10.). Gesendet wird
    # nur, wenn sich die Summe geändert hat (kein Takt, Stille erzeugt keine Meldung).
    from .live import CostMeter, cached_in_tokens, llm_out_tokens

    meter = CostMeter("live" if rt else "pipeline")
    free.lookup()  # exempt auch bei Gratis aus / Wallet-Raum kennen (Rohkosten-Anzeige)
    billed_ueur = [0]
    # Kosten-Ledger (billing/ledger.py): eine Zeile je Call beim Ende, alle Zahler
    from .billing import ledger as ledger_mod
    from .billing.ledger import CallLedger, payer_category, wallet_charged_ueur

    ledger = CallLedger(ctx.room.name, mode, job=str(getattr(ctx.job, "id", "") or ""),
                        t0=job_t0, clock=time.monotonic)
    # Kostenanzeige je Call statt je Job (Handover 21.10., onyx-calm-lumen-G3AW): Basis =
    # abgerechnete Beträge der anderen Jobs desselben Raums seit seiner Anlegezeit (Deploy-
    # Handover, Redispatch). Abrechnung und Ledger-Zeile bleiben je Job; nur der Payload auf
    # `cost` addiert. Beim Start und je Ledger-Takt neu gelesen (der alte Job schreibt beim
    # Handover noch einen Zwischenstand), nie kleiner werdend. Raum unbekannt -> Basis 0.
    call_since = _room_created_iso(ctx.room)
    call_base = {"ueur": 0, "secs": 0.0}

    def _load_call_base() -> None:  # im Thread (SQLite)
        if not call_since:
            return
        try:
            ueur, first = ledger_mod.call_billed_before(ctx.room.name, ledger.job, call_since)
            secs = 0.0
            if first:
                secs = (datetime.fromisoformat(ledger.started_at) - datetime.fromisoformat(first)).total_seconds()
        except Exception as e:  # noqa: BLE001
            logger.warning("[cost] room=%s call base failed: %r", ctx.room.name, e)
            return
        if ueur > call_base["ueur"]:
            if not call_base["ueur"]:
                logger.info("[cost] room=%s job=%s continues call, base_ueur=%d", ctx.room.name, ledger.job, ueur)
            call_base["ueur"] = ueur
        call_base["secs"] = max(call_base["secs"], secs)

    watch = LowBalanceWatch(free if counted else None, wallet, warn_s=low_balance_warn_seconds())
    turns = [0]
    guard_ref: list[CallGuard] = []  # wird unten gesetzt; Budget-Ende braucht den Guard

    from .vorstart import intercept as _vorstart_intercept

    @session.on("metrics_collected")
    def _on_metrics(ev) -> None:  # noqa: ANN001
        m = getattr(ev, "metrics", None)
        # Vorstart (vorstart.py, Review #1159): ein verworfener Vorstart kostet die Person nie etwas; seine
        # Metrik wird bis zur Übernahme zurückgehalten und nur dann gebucht (sie ersetzt den normalen Aufruf)
        try:
            held = _vorstart_intercept(m, _metric_booked)
        except Exception as e:  # noqa: BLE001  Rückfall: buchen wie bisher, nie unberechnet (Nit ein Agent)
            logger.warning("[vorstart] intercept fehler=%s", type(e).__name__)
            held = False
        if held:
            return
        _metric_booked(m)

    def _metric_booked(m) -> None:  # noqa: ANN001
        _book_metric(m)
        ds = getattr(agent, "delta_stream", None)
        if ds is not None:   # Delta-Strom: Tokens je Aufruf zählen (nur Zahlen)
            ds.on_metrics(m)

    def _book_metric(m) -> None:  # noqa: ANN001
        usd = meter.add(m)
        ledger.note_metric(m)
        if usd <= 0:
            return
        # Monatsbudget = alles, was nicht vom Guthaben bezahlt wird (Review #7): Gratis/
        # Demo-Räume ganz, Räume mit Wallet nur ihr Gratis-Teil (PR #93 low). Beenden
        # nur ohne Wallet; mit Wallet zählt der Gratis-Teil, und ein schon erschöpftes
        # Budget lässt den Gratis-Teil beim Start ganz weg (siehe oben).
        if owner_live:  # nur Owner-/Admin-Live zählt in budget.py (Gratis: freetier-Topf)
            month = budget.add_usd(usd)
            if month >= budget.limit_usd() and guard_ref:
                logger.warning("[live-budget] reached %.4f USD in room=%s, ending call", month, ctx.room.name)
                asyncio.create_task(
                    guard_ref[0].end("live_budget", delete_room=True, announce=LIVE_BUDGET_ANNOUNCEMENT)
                )
        watch.add_cost(usd)
        if review.book(usd) and guard_ref:  # Review-Raum: Deckel erreicht -> Ansage + Ende
            asyncio.create_task(guard_ref[0].end("review_budget", delete_room=True,
                                                 announce=REVIEW_BUDGET_ANNOUNCEMENT))
        # Erst Gratis-Topf, Überhang ans Wallet (nur echte Kosten, nie Zeit).
        if free.unlimited or free.owner or free.exempt:
            wallet.exempt = True  # Ausnahme (auch erst im Call still gebunden): nie abbuchen
        end_reason = settle_cost(free if counted else None, wallet, usd)
        if end_reason == "free_limit" and guard_ref:
            logger.warning("[free] daily free budget used up in room=%s, ending call", ctx.room.name)
            asyncio.create_task(
                guard_ref[0].end("free_limit", delete_room=True, announce=FREE_LIMIT_ANNOUNCEMENT)
            )
        elif end_reason == "wallet_empty" and guard_ref:
            logger.warning("[wallet] empty in room=%s, ending call", ctx.room.name)
            asyncio.create_task(
                guard_ref[0].end("wallet_empty", delete_room=True, announce=WALLET_EMPTY_ANNOUNCEMENT)
            )
        # cached = gecachte Input-Tokens (Teilmenge von in), nur Info: Preis bleibt voll.
        if type(m).__name__ == "RealtimeModelMetrics":
            turns[0] += 1
            logger.info(
                "[live-cost] room=%s turn=%d in=%d cached=%d out=%d usd=%.5f total_usd=%.4f",
                ctx.room.name, turns[0], getattr(m, "input_tokens", 0), cached_in_tokens(m),
                getattr(m, "output_tokens", 0), usd, meter.usd,
            )
        elif type(m).__name__ == "LLMMetrics":
            logger.info(
                "[llm-cost] room=%s in=%d cached=%d out=%d cancelled=%s usd=%.5f total_usd=%.4f",
                ctx.room.name, getattr(m, "prompt_tokens", 0), cached_in_tokens(m),
                llm_out_tokens(m), bool(getattr(m, "cancelled", False)), usd, meter.usd,
            )
        billed_ueur[0] += billing_pricing.charge_ueur(usd, wallet.price_mode)  # einmal beim Start bestimmt
        update = meter.take_update()
        if update is None:
            return
        # secs: Sekunden seit Call-Beginn (erster Job dieses Raums, call_base), dieselbe
        # Basis wie die Summe `eur` (beides je Call). Die Anzeige teilt dadurch, nicht durch
        # die Zeit seit Browser-Connect, damit ct/min nach Reload/Handover nicht hochschnellt.
        out = {"eur": round((call_base["ueur"] + billed_ueur[0]) / billing_pricing.UEUR_PER_EUR, 4),
               "mode": update["mode"], "secs": round(time.monotonic() - job_t0 + call_base["secs"])}
        # Posten erkennbar machen: in diesem Call sprach die eigene Stimme (Anzeige "eigener Server")
        if update["basis"].get("selfhost_tts_s") or update["basis"].get("selfhost_tts_chars"):
            out["selfvoice"] = True
        if free.exempt and not free.creator_exempt:
            out.update(usd=update["usd"], basis=update["basis"], prices_as_of=update["prices_as_of"])
        payload = json.dumps(out).encode()

        async def _send_cost() -> None:
            try:
                await ctx.room.local_participant.publish_data(payload=payload, topic="cost")
            except Exception as e:  # noqa: BLE001
                logger.debug("[cost publish] %s", e)
        asyncio.create_task(_send_cost())

    # Power-Modus (power.py, Schalter VOICEHOOK_POWER, Standard aus): ohne Schalter kein Handler.
    if _power.enabled():
        _install_power(ctx, session=session, agent=agent, rt=rt, wallet=wallet, free=free,
                       kb_live=kb_live, book=_book_metric, keyterm=vocab_state.get("keyterm"))

    # Verlaufs-Zusammenfasser (history.py) hat eine eigene Gemini-Instanz: ihre Usage
    # geht in denselben Pfad (meter, Gratis-Topf/Wallet, Anzeige), gleicher Zahler.
    sum_llm = getattr(summarizer, "llm", None)
    if sum_llm is not None:
        def _book_summary(m) -> None:  # noqa: ANN001
            ledger.note_summarizer(m)
            _book_metric(m)

        sum_llm.on("metrics_collected", _book_summary)
    if card_tr_llm is not None:   # Bild-Abschrift (cardctx.py): gleicher Kostenpfad, gleicher Zahler
        card_tr_llm.on("metrics_collected", lambda m: _book_metric(m))
    # v5-Graph-Pflege (nur Schalter v5): eigenes Gemini, Kosten über denselben Buchungspfad.
    # Ohne Schlüssel oder bei Fehler bleibt der Startgraph stehen, der Call läuft normal.
    if v5_graph is not None and os.environ.get("GOOGLE_API_KEY"):
        try:
            from .v5graph import Maintainer, gemini_json

            v5_keeper.append(Maintainer(v5_graph, gemini_json(on_metrics=lambda m: _book_metric(m)),
                                        room=ctx.room.name))
            # Stand aus den stillen Kanälen (Board, Aktivität, Entscheidungen; relay._v5_feed)
            agent.v5_note = v5_keeper[0].note

            def _v5_alive() -> bool:
                # Kein finally im Entrypoint: der kehrt zurück, während der Call weiterläuft. Der
                # Task endet deshalb selbst mit dem Call (CallGuard), mit dem Raum oder per Abbruch.
                if guard_ref and guard_ref[0].ended:
                    return False
                connected = getattr(ctx.room, "isconnected", None)
                return bool(connected()) if callable(connected) else True

            v5_task = asyncio.create_task(v5_keeper[0].run(alive=_v5_alive))
            v5_tasks.append(v5_task)
            if getattr(ctx, "add_shutdown_callback", None) is not None:
                async def _stop_v5(*_a: Any) -> None:
                    v5_task.cancel()

                ctx.add_shutdown_callback(_stop_v5)
        except Exception as e:  # noqa: BLE001
            logger.warning("[v5graph] room=%s Pflege aus: %s", ctx.room.name, type(e).__name__)

    # Eigene Stimme (experimentell, selfhost_cost.py): Sätze vom eigenen Server kosten keine
    # Google-Zeichen (live.metric_cost_usd), bezahlt wird Pod-Zeit, anteilig je Call mit aktiver
    # eigener Stimme, je Takt als Metrik durch denselben Buchungspfad (Anzeige, Topf, Ledger).
    selfhost_clock: list = []
    if not rt and callable(getattr(getattr(session, "tts", None), "selfhost_active", None)):
        from .selfhost_cost import SelfhostClock, backend_of, selfhost_active

        _sh_clock = SelfhostClock(ctx.room.name, str(getattr(ctx.job, "id", "") or ""),
                                  is_active=lambda: selfhost_active(session.tts), book=_book_metric,
                                  backend=lambda: backend_of(session.tts))
        selfhost_clock.append(_sh_clock)
        asyncio.create_task(_sh_clock.run())

    # Operator-Text ab Sprechbeginn (UI-Paket 6): Sobald die Wiedergabe einer
    # Operator-Ausgabe startet (agent_state -> speaking, erster Audio-Frame), geht
    # der volle Text auf `transcript.live` (phase=start), am Ende phase=end mit
    # interrupted. `transcript` bleibt unverändert "tatsächlich gesprochen".
    from .relay import TOPIC_TRANSCRIPT_LIVE

    live_sent: set[str] = set()

    def _pub_live(obj: dict) -> None:
        payload = json.dumps(obj).encode()

        async def _send() -> None:
            try:
                await ctx.room.local_participant.publish_data(payload=payload, topic=TOPIC_TRANSCRIPT_LIVE)
            except Exception as e:  # noqa: BLE001
                logger.debug("[transcript.live publish] %s", e)
        asyncio.create_task(_send())

    # Deltas eigener Text ab Sprechbeginn (Transkript-Lag 19.10.): Zwischenfassungen aus
    # transcription_node (RelayAgent.on_agent_text) nur an Menschen, das Final unten nimmt
    # dieselbe id. Keine Inhalte ins Log.
    # Tatsächlich genutzte Engine je Satz (Produktentscheidung 28.10.: "wer spricht mit welcher Stimme"):
    # {engine, voice, instead?, reason?} aus Deltas Session-TTS bzw. der eigenen Stimme des Operators
    def _tts_tag(op: str | None = None, hid: str = "") -> dict:
        from .selfhost_tts import engine_of, google_voice_short

        ident = VOICED_FOR.get(hid) if hid else op
        try:
            own = voices.tts_for(ident) if (voices is not None and ident) else None
            if own is not None and own is not getattr(session, "tts", None):
                return {"engine": "google", "voice": google_voice_short(own)}
            return engine_of(getattr(session, "tts", None))
        except Exception:  # noqa: BLE001
            return {}

    def _agent_live_pub(msg: dict) -> None:
        if "tts" not in msg:
            tag = _tts_tag(None, str(msg.get("id") or ""))
            if tag:
                msg = {**msg, "tts": tag}
        kw = {} if msg.get("final") else {"destination_identities": human_identities(ctx.room)}
        if kw.get("destination_identities", True):
            _publish_transcript(msg, kw)

    # Delta in der Stimme eines Agenten (Solo, Produktentscheidung 28.10.): Zeile heißt "<Agent> (Delta)",
    # damit klar ist, von welchem Agenten die Info stammt und dass Delta sie nur vorliest
    def _delta_who(hid: str = "") -> str:
        ident = VOICED_FOR.get(hid) if hid else None
        if ident:
            name = operator_line_speaker(ctx.room, ident, op_names)
            return f"{name} ({DELTA_SPEAKER})" if name and name != "Agent" else DELTA_SPEAKER
        if voices is None:
            return DELTA_SPEAKER
        lead = getattr(voices, "lead", None)
        order = sorted(voices.by_identity, key=lambda i: i != lead)
        return solo_mode.delta_speaker(solo_voice["cur"] or voices.delta,
                                       {i: voices.by_identity[i] for i in order},
                                       lambda i: operator_line_speaker(ctx.room, i, op_names),
                                       DELTA_SPEAKER)

    agent_live = AgentLiveText(_agent_live_pub, tseg,
                               lambda d, fn: asyncio.get_running_loop().call_later(d, fn),
                               speaker=_delta_who)
    agent_live_seen: set[str] = set()

    def _on_agent_text(h, chunk: str) -> None:  # noqa: ANN001
        sid = str(getattr(h, "id", "") or "")
        if not sid:
            return
        op = bool(h is not None and handlers.is_operator_speech(h, "")) or bool(
            handlers.operator_text_for and handlers.operator_text_for(h))
        speaking = getattr(session, "agent_state", None) == "speaking" and session.current_speech is h
        agent_live.chunk(sid, chunk, operator=op, speaking=speaking)
        if getattr(agent, "echo", None) is not None:   # Echo-Abgleich ab Sprechbeginn (echo.py)
            agent.echo.chunk(sid, chunk)
        if sid not in agent_live_seen:
            agent_live_seen.add(sid)
            if len(agent_live_seen) > 200:
                agent_live_seen.clear()
                agent_live_seen.add(sid)
            with contextlib.suppress(Exception):
                h.add_done_callback(lambda hh: agent_live.done(
                    sid, getattr(hh, "interrupted", False) is True))

    agent.on_agent_text = _on_agent_text

    live_paused: set[str] = set()
    ref_sent: set[str] = set()

    def _ref_begin(h) -> None:  # noqa: ANN001
        """Bezug auf Karte/Entscheidung (sayref.py): Sprechbeginn einer Aussage mit geprüftem Bezug ->
        transcript.live phase=ref, Ende/Abbruch -> ref_end; die Seite öffnet das Fenster (nur wenn zu)
        und hebt hervor, solange der Satz läuft. Operator-Aussage: Bezug aus ihrem say; Deltas eigene
        Antwort: der von show_ref vorgemerkte. Nur Metadaten im Log."""
        sid = str(getattr(h, "id", "") or "")
        if not sid or sid in ref_sent:
            return
        ref = handlers.operator_ref_for(h) if handlers.operator_ref_for else None
        role = "operator"
        if ref is None and not (handlers.is_operator_speech and handlers.is_operator_speech(h, "")):
            ref, role, agent.ref_pending = agent.ref_pending, "agent", None
        if not ref:
            return
        ref_sent.add(sid)
        if len(ref_sent) > 200:
            ref_sent.clear()
            ref_sent.add(sid)
        logger.info("[say.ref] kind=%s role=%s", ref.get("kind"), role)
        _pub_live({"phase": "ref", "role": role, "id": sid, "ref": ref})

        def _ref_done(hh) -> None:  # noqa: ANN001
            ref_sent.discard(sid)
            _pub_live({"phase": "ref_end", "role": role, "id": sid,
                       "interrupted": bool(getattr(hh, "interrupted", False))})
        try:
            h.add_done_callback(_ref_done)
        except Exception as e:  # noqa: BLE001
            logger.debug("[say.ref done-callback] %s", e)

    @session.on("agent_state_changed")
    def _on_agent_state(ev) -> None:  # noqa: ANN001
        cur_h = session.current_speech
        cur_id = str(getattr(cur_h, "id", "") or "")
        if getattr(ev, "new_state", None) == "listening":
            agent.ref_pending = None   # Antwort fiel aus: der Bezug gilt nur für diese Antwort
        elif getattr(ev, "new_state", None) == "speaking" and cur_h is not None:
            with contextlib.suppress(Exception):
                _ref_begin(cur_h)
        phase = operator_live_phase(getattr(ev, "new_state", None), cur_id, live_sent, live_paused)
        if phase:  # livekit pausiert/setzt die Operator-Ausgabe fort (false interruption)
            _pub_live({"phase": phase, "role": "operator", "id": cur_id})
        if getattr(ev, "new_state", None) != "speaking":
            return
        tseg.agent_speaking(getattr(ev, "created_at", None) or time.time())
        h = session.current_speech
        hid = str(getattr(h, "id", "") or "")
        if hid:
            agent_live.speaking(hid)
        text = handlers.operator_text_for(h) if handlers.operator_text_for else None
        sid = str(getattr(h, "id", "") or "")
        if not text or not sid or sid in live_sent:
            return
        live_sent.add(sid)
        op = handlers.operator_owner_for(h, text) if handlers.operator_owner_for else None
        tag = {"op": op, "speaker": operator_line_speaker(ctx.room, op, op_names)} if op else {}
        tts_now = _tts_tag(op)
        _pub_live({"phase": "start", "role": "operator", "id": sid, "text": text, **tag,
                   **({"tts": tts_now} if tts_now else {})})

        def _done(hh) -> None:  # noqa: ANN001
            live_sent.discard(sid)
            live_paused.discard(sid)
            _pub_live({"phase": "end", "role": "operator", "id": sid,
                       "interrupted": bool(getattr(hh, "interrupted", False)), **tag})
        try:
            h.add_done_callback(_done)
        except Exception as e:  # noqa: BLE001
            logger.debug("[transcript.live done-callback] %s", e)

    # Alles tatsächlich Gesprochene (Eigenantworten + Operator-Sätze, beide Modi)
    # -> Browser-Transkript; bei Abbruch nur der gesprochene Teil (synchronized transcript)
    @session.on("conversation_item_added")
    def _on_item(ev) -> None:  # noqa: ANN001
        item = getattr(ev, "item", None)
        if getattr(item, "role", None) != "assistant":
            return
        text = (getattr(item, "text_content", "") or "").strip()
        from .live import is_no_speech

        if not text or is_no_speech(text):
            return
        dec_hub.note_spoken(text)  # Bezug eines freien Ja/Nein (decisions.Hub.voice_cmd)
        h = session.current_speech
        role = "operator" if handlers.is_operator_speech(h, text) else "agent"
        if solo.pending:   # was nach dem Turn zu hören war, für den einen Agenten
            # Review #1063: eine say des Agenten ist keine Antwort von Delta. Sonst stünde im Ereignis
            # "Delta hat schon geantwortet: <eigene say>" und der Agent schwiege zu Unrecht.
            solo.spoken(text, time.time(), own_say=role == "operator")
            _solo_arm()
        if v5_keeper:   # v5-Graph: tatsächlich Gesprochenes von Delta bzw. Agent
            try:
                v5_keeper[0].note("Agent (Sprechauftrag)" if role == "operator" else "Delta", text)
            except Exception as e:  # noqa: BLE001  nie den Transkript-Pfad stören, kein Inhalt im Log
                logger.warning("[v5graph] note: %s", type(e).__name__)
        hid = str(getattr(_speech_ctx_handle(h), "id", "") or "")
        if getattr(agent, "echo", None) is not None:   # tatsächlich Gesprochenes (echo.py)
            agent.echo.spoken(hid, text)
        pend = agent_live.final(hid)
        msg = {"role": role, "text": text, "speaker": _delta_who(hid),
               **tseg.agent(getattr(item, "id", None), getattr(item, "created_at", None), pending_id=pend),
               **transcript_final_flags(item)}
        if role == "operator":
            # Name und Identität des sendenden Operators (Chip-Farbe, Name im Transkript)
            op = handlers.operator_owner_for(h, text) if handlers.operator_owner_for else None
            msg["speaker"] = operator_line_speaker(ctx.room, op, op_names)
            if op:
                msg["op"] = op
        tts_now = _tts_tag(msg.get("op"), hid)
        if tts_now:
            msg["tts"] = tts_now
        if kb_ann is not None:   # schon Gehörtes nicht doppelt ansagen; say eines Gast-Agenten zählt nie (10d)
            peer = ctx.room.remote_participants.get(op) if role == "operator" and op else None
            if role != "operator" or (peer is not None and (kb_live.owner_agent(peer) if kb_live is not None
                                                             else kanban_delta.is_owner_agent(peer))):
                kb_ann.heard(text)
        call_tx.note(msg)   # Verlauf für eigene Agenten (finale Zeile von Delta bzw. Agent)
        payload = json.dumps(msg).encode()

        async def _send() -> None:
            try:
                await ctx.room.local_participant.publish_data(payload=payload, topic="transcript")
            except Exception as e:  # noqa: BLE001
                logger.warning("[agent-transcript publish] %s", e)
        asyncio.create_task(_send())

    def _own_wallet_ueur(mem_ueur: int, account: str | None) -> int:
        # Nur Abbuchungen DIESES Jobs: min(Zähler des Chargers, usage des Raums seit Start).
        # usage allein zählte Handover-Nachfolger und Telefon-Minuten (mode phone, eigene
        # Spalte sip_billed_ueur) mit, der Zähler allein das gekappte letzte Ereignis.
        return min(mem_ueur, wallet_charged_ueur(ctx.room.name, account, ledger.started_at))

    def _ledger_row(reason: str, *, wallet_db: bool = True) -> dict:
        """wallet_db=False: ohne DB-Zugriff (Schnappschuss im Event-Loop für den Zwischenstand,
        charged_wallet_ueur = Zähler des Chargers, wird im Thread mit usage abgeglichen)."""
        rec = ledger.row(
            meter=meter,
            payer=payer_category(operator=free.exempt, owner=free.owner or wallet.exempt, wallet=paid,
                                 free=free.known and not free.exempt, review=review.active,
                                 exempt_creator=free.creator_exempt),
            account_id=wallet.account or free.account,
            human_speech_s=getattr(getattr(agent, "gate", None), "passed_s", None),
            charged_free_ueur=free.charged_ueur,
            charged_wallet_ueur=wallet.charged_ueur,
            billed_ueur=billed_ueur[0],
            end_reason=reason,
        )
        if wallet_db:
            rec["charged_wallet_ueur"] = _own_wallet_ueur(rec["charged_wallet_ueur"], wallet.account)
        return rec

    def _on_call_end() -> None:  # CallGuard on_end: nach session.aclose, vor shutdown
        for t in v5_tasks:  # v5-Graph-Pflege: kein Modellaufruf mehr nach Call-Ende
            t.cancel()
        for sc in selfhost_clock:  # Rest der Pod-Zeit buchen, solange Wallet/Topf noch offen
            sc.stop()
        if paid:
            wallet.close()
        ledger.write(lambda: _ledger_row(guard.end_reason or "unknown"))

    async def _ledger_on_shutdown(reason: str) -> None:  # Ende ohne CallGuard (Drain, Absturz)
        for sc in selfhost_clock:
            sc.stop()
        ledger.write(lambda: _ledger_row(guard.end_reason or f"shutdown:{reason}"))

    async def _ledger_checkpoint(why: str) -> None:
        """Zwischenstand (end_reason='running', billing/ledger.py): nach einem SIGKILL fehlen
        höchstens checkpoint_seconds(). Abgebucht wird hier nichts (das macht settle_cost je
        Kostenereignis), die Zeile ist der Beleg. Schnappschuss im Event-Loop, SQLite nur im
        Thread: eine belegte billing.sqlite (busy timeout) hält nie Audio/Turns an."""
        if ledger.written:
            return
        try:
            snap = _ledger_row(ledger_mod.RUNNING, wallet_db=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("[ledger] checkpoint room=%s snapshot failed: %r", ctx.room.name, e)
            return
        acc = wallet.account

        def _build() -> dict:
            snap["charged_wallet_ueur"] = _own_wallet_ueur(snap["charged_wallet_ueur"], acc)
            return snap

        if await asyncio.to_thread(ledger.checkpoint, _build) and why != "tick":
            logger.info("[ledger] checkpoint room=%s job=%s (%s)", ctx.room.name, ledger.job, why)

    async def _ledger_ticker() -> None:
        every = ledger_mod.checkpoint_seconds()
        while not guard.ended and not ledger.written:
            await asyncio.sleep(every)
            if guard.ended or ledger.written:
                return
            await _ledger_checkpoint("tick")
            await asyncio.to_thread(_load_call_base)  # Stand des abgelösten Jobs (Handover)
            # tote Zeilen anderer Jobs (SIGKILL) schließen, ebenfalls nie im Event-Loop
            await asyncio.to_thread(ledger_mod.close_stale_throttled)

    def _ledger_on_agent_join(p: Any) -> None:
        # Ein weiterer Delta kommt (handover before: der alte wird gleich hart gestoppt):
        # Stand jetzt sichern, nicht erst im nächsten Takt.
        if getattr(p, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT and not guard.ended:
            asyncio.create_task(_ledger_checkpoint("agent_joined"))

    if add_cb is not None:
        add_cb(_ledger_on_shutdown)

    async def _callstate_on_shutdown(reason: str) -> None:  # Drain/Stopp: Wartendes noch schreiben
        for sv in call_state.values():
            with contextlib.suppress(Exception):
                await asyncio.to_thread(sv.flush)

    if add_cb is not None:
        add_cb(_callstate_on_shutdown)

    async def _kanban_on_shutdown(reason: str) -> None:  # Call-Ende: wartende Kanban-Schreibvorgänge
        if kb_live is not None:
            with contextlib.suppress(Exception):
                await kb_live.drain()
            kb_live.close()

    if add_cb is not None:
        add_cb(_kanban_on_shutdown)

    def _mark_ended_call(room: str, reason: str) -> None:
        for sv in call_state.values():  # löschen, danach nie wieder schreiben
            sv.discard()
        _mark_room_ended(room, reason)

    # Cost caps armed BEFORE session.start so even a hanging start is bounded.
    guard = CallGuard(
        ctx,
        session,
        max_seconds=call_cap_seconds(max_call_seconds(), free.creator_exempt),
        idle_seconds=idle_no_human_seconds(),
        agent_idle_seconds=idle_no_human_agent_seconds(),
        live=rt,
        on_end=_on_call_end,
        mark_ended=_mark_ended_call,
        on_quota=handlers.quota_drop,
    )
    guard_ref.append(guard)
    guard.start()
    # LLM-Fehler (402/429/5xx/Timeout): Call bleibt, Delta sagt gedrosselt einen Hinweissatz,
    # 402/RESOURCE_EXHAUSTED einmal je Call als [llm-billing] (Prod 20.10., llmguard.py)
    LLMFailureGuard(session, room=getattr(ctx.room, "name", ""), live=rt,
                    has_agent=lambda: guard.waiting_agents() > 0).attach()
    asyncio.create_task(_ledger_checkpoint("start"))  # Zeile ab Sekunde 0 (SIGKILL 20.10.)
    await asyncio.to_thread(_load_call_base)  # Anzeige je Call (Handover), vor dem ersten Payload
    ctx.room.on("participant_connected", _ledger_on_agent_join)
    ledger_task = asyncio.create_task(_ledger_ticker())
    if add_cb is not None:
        async def _stop_ledger_ticker(_reason: str) -> None:
            ledger_task.cancel()

        add_cb(_stop_ledger_ticker)
    if review.active and await asyncio.to_thread(review.check_start):
        asyncio.create_task(guard.end("review_budget", delete_room=True,
                                      announce=REVIEW_BUDGET_ANNOUNCEMENT))
    if counted:
        loop = asyncio.get_running_loop()

        def _free_state_pub(obj: dict) -> None:
            payload = json.dumps(obj).encode()

            async def _send() -> None:
                try:
                    await ctx.room.local_participant.publish_data(
                        payload=payload, topic=TOPIC_FREE_STATE, reliable=True
                    )
                except Exception as e:  # noqa: BLE001
                    logger.debug("[free.state publish] %s", e)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_send()))

        free.on_state = _free_state_pub
        free.start(guard)

    async def _warn(p: dict) -> None:
        await publish_notice(ctx.room, p)
        speak_notice(session, p.get("text") or low_balance_announcement(), live=rt)

    # Ein Mensch im Call hat bezahlt bzw. sich still als Ausnahme-Konto gebunden
    # (POST /api/room/pay, Browser meldet es mit Topic vh.payer). Die Bindung kommt aus
    # der DB, das Paket ist nur der Anstoß. Neues Wallet: Delta sagt kurz danke.
    payer_state = {"thanked": False}

    async def _payer_changed() -> None:
        had = wallet.account
        await asyncio.to_thread(wallet.refresh)
        if counted:
            await asyncio.to_thread(free.refresh_account)
        if kb_bind is not None:   # Konto gebunden: Kanban-Abo und gemerkte Vorschläge (idempotent, 10.5)
            with contextlib.suppress(Exception):
                kb_bind()
        if kb_live is not None:   # Konto erst jetzt gebunden: Abo, Stand nachziehen (idempotent)
            with contextlib.suppress(Exception):
                kb_live.bind()
        if wallet.account is not None and had is None:
            logger.info("[wallet] room=%s now paid by a person in the call", ctx.room.name)
            if not payer_state["thanked"] and not _v5mode.blocks("danke-zahler"):
                payer_state["thanked"] = True
                speak_notice(session, payer_thanks(), live=rt)

    def _on_payer_packet(pkt: Any) -> None:
        if getattr(pkt, "topic", "") != TOPIC_PAYER:
            return
        p = getattr(pkt, "participant", None)
        if p is None or not is_human(p):
            return
        asyncio.create_task(_payer_changed())

    ctx.room.on("data_received", _on_payer_packet)

    # Vokabular im laufenden Call (Produktentscheidung 19.10.): ein Operator hat dem Konto des Zahlers
    # Begriffe/Korrekturen hinzugefügt (POST /api/bridge/vocab). Das Paket kommt vom Server
    # (kein Teilnehmer) und ist leer; die Liste liest der Worker selbst aus der DB, für
    # dasselbe Konto wie beim Job-Start. Korrekturen gelten sofort, Normal auch die
    # Deepgram-Keyterms (Reconnect in einer Sprechpause); Live-Wortliste erst im nächsten Call.
    async def _vocab_reload() -> None:
        v = await asyncio.to_thread(vocab_mod.for_room, wallet.account, free.account)
        fix = vocab_mod.Fixer(v.fixes, v.terms)
        vocab_state["fix"] = fix
        keyterms = False
        if not rt:
            agent.vocab_fix = fix or None
            vocab_state["keyterm"] = vocab_mod.deepgram_keyterms(v)  # auch für neue STT weiterer Menschen
            try:
                keyterms = await apply_keyterms(getattr(session, "stt", None), vocab_state["keyterm"])
            except Exception as e:  # noqa: BLE001  Korrekturen gelten trotzdem
                logger.warning("[vocab] keyterm reload: %s", type(e).__name__)
        logger.info("[vocab] reloaded room=%s terms=%d fixes=%d keyterms=%s", ctx.room.name,
                    len(v.terms), len(v.fixes), keyterms)

    def _on_vocab_packet(pkt: Any) -> None:
        if getattr(pkt, "topic", "") != vocab_mod.TOPIC_RELOAD or getattr(pkt, "participant", None) is not None:
            return  # nur der Server stößt an, nie ein Teilnehmer
        task = vocab_state["task"]
        if task is not None and not task.done():
            vocab_state["again"] = True  # läuft schon: danach noch einmal lesen
            return

        async def _run() -> None:
            while True:
                vocab_state["again"] = False
                try:
                    await _vocab_reload()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[vocab] reload failed: %s", type(e).__name__)
                if not vocab_state.get("again"):
                    return

        vocab_state["task"] = asyncio.create_task(_run())

    ctx.room.on("data_received", _on_vocab_packet)

    # Owner-Ausnahme (VH_FREE_EXEMPT_KEYS): keine Low-Balance-Warnung, weder Notice
    # noch Ansage (Produktentscheidung 02.10.). Live-Monatssperre, Gratis-/Wallet-Ende bleiben.
    if (counted or paid) and not free.owner and not wallet.exempt:
        watch.start(guard, _warn)
    # Explicit room options (don't rely on lib defaults). close_on_disconnect=False
    # (Vorfall 06.10.: Reload beendete den Call sofort mit
    # session_close:participant_disconnected). Das Ende gehört allein dem CallGuard
    # (120 s ohne Mensch, Raum löschen); kommt der Mensch zurück, verknüpft
    # relink_room_io RoomIO neu mit ihm, auch mit neuer Identität.
    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=room_io.RoomOptions(**ROOM_OPTIONS_KW),
    )
    ctx.room.on("participant_connected", lambda p: relink_room_io(session, ctx.room, p))
    ctx.room.on("track_published", lambda _pub, p: relink_room_io(session, ctx.room, p))  # Mikro kommt später

    # call_me-Telefon (kind SIP) im selben Raum: Eingang folgt dem Mikro mit Ton (follow_live_input)
    def _follow_input(*_a: Any) -> None:
        with contextlib.suppress(Exception):
            follow_live_input(session, ctx.room)

    ctx.room.on("participant_connected", _follow_input)
    ctx.room.on("participant_disconnected", _follow_input)
    ctx.room.on("track_published", _follow_input)
    ctx.room.on("track_unpublished", _follow_input)
    ctx.room.on("track_muted", _follow_input)
    ctx.room.on("track_unmuted", _follow_input)
    ctx.room.on("participant_attributes_changed", _follow_input)
    _follow_input()   # RoomIO beim Start an einem Bridge-Agenten statt am Menschen: gleich umhängen
    def _extra_pub(obj: dict, kw: dict) -> None:
        call_tx.note(obj)   # nur finale Zeilen zählen (CallTranscript.note)
        _publish_transcript(obj, kw)

    _wire_extra_humans(ctx, session, live=rt, keyterm=keyterm, vocab_state=vocab_state,
                       publish=_extra_pub)
    # Agent war schon vor voice-ai im Raum (Operator-Join dispatcht voice-ai erst)
    await handlers.on_agent_presence(operator_agent_present(ctx.room), operator_agent_name(ctx.room),
                                     operator_user_name(ctx.room))
    # v5 (v5mode): keine eigenen Ansagen von Delta (Agent kommt gleich, Beitritts-Ansagen, Menschen
    # ansagen, Begrüßung); der Call-Zustand steht auf der Seite. Telefon-Eröffnung bleibt (am
    # Telefon gibt es keine Seite, ohne Satz hört der Anrufer nur Stille).
    if not _v5mode.blocks("start-ansagen"):
        wire_agent_coming(session, ctx.room, live=rt)
        wire_join_announce(session, ctx.room, live=rt, voices=voices)
        from .humanannounce import wire_human_announce  # noqa: PLC0415

        wire_human_announce(session, ctx.room, live=rt, is_human=is_human)  # Menschen kurz ansagen
        wire_greeting(session, ctx.room, live=rt, review=review.active)
    wire_phone_opening(session, ctx.room, live=rt, review=review.active)


def _wire_extra_humans(ctx: Any, session: Any, *, live: bool, keyterm: list | None,
                       vocab_state: dict, publish: Callable[[dict, dict], None]) -> Any:
    """Weitere Menschen im Call (extrahumans.py, Produktentscheidung 20.10.): eigener STT-Strom je weiterem
    hörbarem Browser-Menschen, Mitschrift mit Sprecher-Label, Finals auch an die Agenten.
    Nur Normal-Modus. Registriert NACH relink/follow_input, damit `linked` schon stimmt."""
    if live:
        return None
    from livekit.agents import MetricsCollectedEvent

    from .extrahumans import ExtraHumans, Segments, extra_label

    seg = Segments()

    def _stt() -> Any:
        kt = vocab_state.get("keyterm", keyterm)  # nach einem Vokabular-Reload die neue Liste
        st = build_stt(**({"keyterm": kt} if kt else {}))

        def _metrics(ev: Any) -> None:  # Kosten wie die Session-STT (Wallet, Kostenanzeige)
            with contextlib.suppress(Exception):
                session.emit("metrics_collected", MetricsCollectedEvent(metrics=ev))
        with contextlib.suppress(Exception):
            st.on("metrics_collected", _metrics)
        return st

    def _text(ident: str, text: str, final: bool) -> None:
        fix = vocab_state.get("fix")
        if fix:
            with contextlib.suppress(Exception):
                text = fix(text)
        msg = {"role": "user", "text": text, **seg.next(ident, final=final),
               "speaker": extra_label(ctx.room, ident),
               "speaker_owner": speaker_owner(ctx.room.remote_participants.get(ident))}
        publish(msg, {} if final else {"destination_identities": human_identities(ctx.room)})

    def _linked() -> str | None:
        rio = getattr(session, "_room_io", None)
        return getattr(getattr(rio, "linked_participant", None), "identity", None)

    extra = ExtraHumans(stt_factory=_stt, on_text=_text, linked=_linked)

    def _sync(*_a: Any) -> None:
        with contextlib.suppress(Exception):
            extra.sync(ctx.room)

    for ev in ("participant_connected", "participant_disconnected", "track_subscribed",
               "track_unsubscribed", "track_muted", "track_unmuted", "participant_attributes_changed"):
        ctx.room.on(ev, _sync)
    add_cb = getattr(ctx, "add_shutdown_callback", None)
    if add_cb is not None:
        add_cb(extra.aclose)
    _sync()
    return extra


OPS_TURN_SAFETY_S = 6.0  # gesammelte Finals ohne Turn-Ende: spätestens so lange nach dem letzten an Operatoren
OPS_TURN_HARD_S = 20.0   # ... und auch wenn user_state hängt (Tab zu mitten im Satz) nie länger als so


class OperatorTurnBuffer:
    """Normal-Modus: Nutzer-Finals (transcript-Nachrichten) eines livekit-Turns sammeln;
    take() gibt sie als EINE Nachricht zurück (id/t/speaker des ersten Fragments, Texte mit
    Leerzeichen verbunden, _parts = Anzahl Fragmente) und leert den Puffer."""

    def __init__(self) -> None:
        self._msgs: list[dict] = []
        self._seqs: list[int] = []   # agent.user_turn_seq je Fragment (solo_wake: Weitergabe je Turn, D8)
        self.since: float | None = None  # monotonic, erstes noch offenes Final

    def add(self, msg: dict, seq: int | None = None) -> None:
        if not self._msgs:
            self.since = time.monotonic()
        self._msgs.append(msg)
        if seq is not None:
            self._seqs.append(seq)

    def take(self) -> dict | None:
        if not self._msgs:
            return None
        msgs, self._msgs, self.since = self._msgs, [], None
        seqs, self._seqs = self._seqs, []
        text = " ".join(" ".join(str(m.get("text") or "").split()) for m in msgs).strip()
        # Review #928 (3): Besitzer nur, wenn JEDES Fragment vom Besitzer kam
        return {**msgs[0], "text": text, "final": True, "_parts": len(msgs),
                "_seqs": frozenset(seqs) if seqs else None,
                "speaker_owner": all(m.get("speaker_owner") is True for m in msgs)}


class OperatorReactions:
    """Ereignisbasiert (kein Zeitfenster): hat ein Operator auf den zuletzt an ihn gesendeten
    Nutzer-Turn geantwortet (operator.say)? Wenn nicht, ist das nächste Fragment
    eine Ergänzung desselben Gedankens (Live-Call 27.10.2026: "Es kostet ja a einhundert Chip."
    + "Pro Stunde?" kamen als zwei Turns, der Router antwortete auf die Hälfte).
    plan() liefert je Operator None (neuer Turn) oder (vorige id, bisheriger Text)."""

    # Nur eine say ist eine Antwort an den Menschen; activity/status schickt ein Router laufend
    # (Board, Fortschritt), sie zählten sonst fast immer als Reaktion und die Ergänzung griffe nie.
    # delta.tell (Sprechanweisung an Delta, #897) ist ebenfalls eine Antwort: Live 10.11. (Call
    # solar-swift-clear-3A3N) galt im Call "kein say", kein Operator reagierte je per say, und jeder neue
    # Turn hing 5 Minuten lang als "Ergänzung" am alten (ein Segment mit 1161 Zeichen, 12-mal neu gesendet).
    REACT_TOPICS = ("operator.say", "delta.tell")

    def __init__(self) -> None:
        self._sent: dict[str, tuple[str, str]] = {}  # Identität -> (Turn-id, gesendeter Text)

    def sent(self, ident: str, turn_id: str, text: str) -> None:
        self._sent[ident] = (turn_id, text)

    def reacted(self, ident: str) -> None:
        self._sent.pop(ident, None)

    def on_packet(self, topic: str, ident: str) -> None:
        if topic in self.REACT_TOPICS:
            self.reacted(ident)

    def forget(self, ident: str) -> None:
        self._sent.pop(ident, None)

    def spoken(self) -> None:
        """Delta hat gesprochen (eigene Antwort oder vorgelesene Operator-Aussage): der nächste Satz des
        Menschen reagiert darauf und ist ein neuer Turn, keine Ergänzung (Live 10.11., s. REACT_TOPICS)."""
        self._sent.clear()

    def pending(self, ident: str) -> tuple[str, str] | None:
        return self._sent.get(ident)


class TranscriptSegments:
    """Segment-IDs und Sprechbeginn für `transcript` (Overlay: eine Zeile je Turn und
    Sprecher, am Platz aktualisiert, nach t sortiert).

    Nutzer: id = item_id des Providers (Gemini Live: je Turn), sonst eigene je Segment; nach
    einem final beginnt das nächste Segment mit neuer id. hold_turn (Normal-Modus, Inhaber
    17.10.): die id gilt bis zum livekit-Turn-Ende (user_turn_end), text = alle Finals des
    Turns plus die laufende Fassung, die Mitschrift zeigt EINE Zeile je Turn. t = Sprechbeginn laut VAD
    (user_state speaking), höchstens so alt wie MAX_LAG_S, sonst die erste Zwischenfassung.
    Agent: id = id der Chat-Nachricht (je Antwort eindeutig), t = Wiedergabebeginn."""

    MAX_LAG_S = 30.0
    # Gehaltene Zeile schließen (Produktentscheidung 06.11.2026, rapid-nova-signal-ST27: ohne say und mit stillem
    # v5-Delta endete der Turn nie, dieselbe id wuchs auf 46 Fassungen/4240 Zeichen, jede weckte die
    # Helfer neu): nach HOLD_GAP_S Pause seit dem letzten Final oder HOLD_MAX_S Zeilenalter beginnt
    # das nächste Stück eine neue Zeile (nie mitten in einer laufenden Zwischenfassung).
    HOLD_GAP_S = 8.0
    HOLD_MAX_S = 60.0

    def __init__(self, clock: Callable[[], float] = time.time, hold_turn: bool = False) -> None:
        self._clock = clock
        self._hold = hold_turn
        self._parts: list[str] = []          # Finals des offenen Turns (hold_turn)
        self.held_since: float | None = None  # monotonic, erstes Final des offenen Turns
        self._n = 0
        self._uid: str | None = None
        self._ut: float | None = None
        self._vad_t: float | None = None
        self._agent_t: float | None = None
        self._used: set[str] = set()
        self._other_spoke = False   # hold_turn: Delta/Agent sprach, seit die Zeile offen ist
        self._frag_open = False     # hold_turn: laufendes Stück (Zwischenfassung ohne Final)
        self._line_at: float | None = None   # hold_turn: Beginn der Zeile (clock)
        self._final_at: float | None = None  # hold_turn: letztes Final der Zeile (clock)

    def _fresh(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{int(self._clock() * 1000):x}-{self._n}"

    def user_speaking(self, at: float) -> None:
        self._vad_t = at

    def agent_speaking(self, at: float) -> None:
        self._agent_t = at
        if self._uid is not None:
            self._other_spoke = True

    def user(self, item_id: str | None, final: bool, text: str | None = None) -> dict:
        now = self._clock()
        # Live-Bug 29.10. (flux-onyx-bold-FEUA): sprach Delta/ein Agent, steht deren Zeile unter der
        # gehaltenen; das nächste Stück des Turns beginnt eine neue Zeile, sonst bleibt es oben
        # verborgen (Live-Zeile tickt nur die neueste Zeile). held_since bleibt (Operator-Takt).
        stale = (self._final_at is not None and now - self._final_at >= self.HOLD_GAP_S) or (
            self._line_at is not None and now - self._line_at >= self.HOLD_MAX_S)
        split = self._hold and self._uid is not None and (self._other_spoke or stale) and not self._frag_open
        if split:
            self._uid = None
        if self._uid is None or (item_id and item_id != self._uid):
            held = self.held_since if split else None
            self._other_spoke = False
            uid = item_id if item_id and item_id not in self._used else self._fresh("u")
            self._uid, self._used = uid, self._used | {uid}
            self._parts, self.held_since = [], held  # neue Zeile: kein Text des vorigen Turns
            self._line_at, self._final_at = now, None
            vad = self._vad_t
            self._ut = vad if vad is not None and 0 <= now - vad <= self.MAX_LAG_S else now
            self._vad_t = None
        out = {"id": self._uid, "t": round(self._ut, 3), "final": final}
        self._frag_open = not final
        if self._hold and text is not None:
            cur = " ".join(text.split())
            out["text"] = " ".join([*self._parts, cur]).strip()
            if final and cur:
                self._final_at = now
                self._parts.append(cur)
                if self.held_since is None:
                    self.held_since = time.monotonic()
            return out
        if final:
            self._uid = self._ut = None
        return out

    def user_turn_end(self) -> None:
        """hold_turn: livekit-Turn zu, das nächste Sprechen beginnt eine neue Zeile."""
        self._uid = self._ut = None
        self._parts, self.held_since = [], None
        self._other_spoke = self._frag_open = False
        self._line_at = self._final_at = None

    def _agent_start(self, created_at: float | None = None) -> float:
        now = self._clock()
        return self._agent_t if self._agent_t is not None and now - self._agent_t <= self.MAX_LAG_S \
            else (created_at or now)

    def agent_pending(self, speech_id: str) -> tuple[str, float]:
        """Zwischenfassung von Deltas laufender Ausgabe (AgentLiveText): id je SpeechHandle,
        t = Wiedergabebeginn. Das Final übernimmt die id (agent(..., pending_id=))."""
        aid = f"a-{speech_id}"
        if aid in self._used:
            aid = self._fresh("a")
        self._used.add(aid)
        return aid, round(self._agent_start(), 3)

    def agent(self, item_id: str | None, created_at: float | None, pending_id: str | None = None) -> dict:
        t = self._agent_start(created_at)
        self._agent_t = None
        if pending_id:
            return {"id": pending_id, "t": round(t, 3), "final": True}
        aid = item_id if item_id and item_id not in self._used else self._fresh("a")
        self._used.add(aid)
        return {"id": aid, "t": round(t, 3), "final": True}


def _speech_ctx_handle(fallback: Any) -> Any:
    """SpeechHandle des laufenden Sprech-Tasks (livekit-ContextVar), sonst fallback."""
    try:
        from livekit.agents.voice.agent_activity import _SpeechHandleContextVar

        h = _SpeechHandleContextVar.get(None)
        if h is not None:
            return h
    except Exception:  # noqa: BLE001
        pass
    return fallback


def transcript_final_flags(item: object) -> dict:
    """Zusatzfelder des Finals: livekit kürzt den Text nach einem Abbruch auf das Gesprochene
    (synchronized_transcript) und setzt ChatMessage.interrupted; die Seite markiert die Zeile
    dann als abgebrochen (Produktentscheidung 20.10.: Mitschrift zeigte den vollen Text)."""
    return {"interrupted": True} if getattr(item, "interrupted", False) is True else {}


def operator_live_phase(new_state: object, sid: str, live_sent: set[str],
                        paused: set[str]) -> str | None:
    """transcript.live pause/resume: livekit pausiert eine laufende Operator-Ausgabe bei
    Nutzer-VAD (false interruption, Handle bleibt offen, agent_state speaking -> listening)
    und setzt sie fort. Die Seite deckt im Sprechtempo auf und soll in der Pause stehen
    bleiben. Je Ausgabe höchstens einmal pause bis zum nächsten resume."""
    if not sid or sid not in live_sent:
        return None
    if new_state == "speaking":
        if sid in paused:
            paused.discard(sid)
            return "resume"
        return None
    if sid in paused:
        return None
    paused.add(sid)
    return "pause"


class AgentLiveText:
    """Deltas Mitschrift ab Sprechbeginn (Transkript-Lag, Produktentscheidung 19.10.). livekit meldet
    Deltas Satz erst nach dem Ende der Wiedergabe (conversation_item_added nach
    wait_for_playout, agent_activity 1.8.3), die Zeile kam so um die ganze Satzdauer zu spät.
    Jetzt: was transcription_node ausgibt (RelayAgent.on_agent_text), geht ab dem ersten
    Audio-Frame als Zwischenfassung (final:false, wachsender Text, eine id je Ausgabe) an
    die Menschen; das Final aus conversation_item_added nimmt dieselbe id und setzt den
    tatsächlich gesprochenen Text. Vor dem Sprechbeginn wird nur gesammelt (Abbruch vor dem
    ersten Wort: keine Zeile). Operator-Ausgaben nie (dort gibt es transcript.live).
    Höchstens ein Paket je MIN_GAP_S, das erste ohne Verzögerung."""

    MIN_GAP_S = 0.25

    def __init__(self, publish: Callable[[dict], None], seg: TranscriptSegments,
                 later: Callable[[float, Callable[[], None]], Any],
                 clock: Callable[[], float] = time.monotonic,
                 speaker: Callable[[str], str] = lambda _sid: DELTA_SPEAKER) -> None:
        self._publish = publish
        self._speaker = speaker
        self._seg = seg
        self._later = later
        self._clock = clock
        self._st: dict[str, dict] = {}
        self._closed: set[str] = set()

    def chunk(self, sid: str, text: str, *, operator: bool = False, speaking: bool = False) -> None:
        if not sid or sid in self._closed:
            return
        st = self._st.setdefault(sid, {"text": "", "id": None, "t": None, "sent": "",
                                       "last": None, "timer": None, "speaking": False, "skip": False})
        st["text"] += text
        if operator:
            st["skip"] = True
        if speaking:
            st["speaking"] = True
        self._pump(sid)

    def speaking(self, sid: str) -> None:
        st = self._st.get(sid)
        if st is None or sid in self._closed:
            return
        st["speaking"] = True
        self._pump(sid)

    def _pump(self, sid: str) -> None:
        st = self._st.get(sid)
        if st is None or st["skip"] or not st["speaking"] or st["timer"] is not None:
            return
        last = st["last"]
        wait = 0.0 if last is None else self.MIN_GAP_S - (self._clock() - last)
        if wait > 0:
            def fire() -> None:
                st["timer"] = None
                self._send(sid)
            st["timer"] = self._later(wait, fire)
            return
        self._send(sid)

    def _send(self, sid: str) -> None:
        from .live import is_no_speech

        st = self._st.get(sid)
        if st is None or sid in self._closed or st["skip"]:
            return
        text = " ".join(st["text"].split())
        if not text or text == st["sent"] or is_no_speech(text):
            return
        if st["id"] is None:
            st["id"], st["t"] = self._seg.agent_pending(sid)
        st["sent"], st["last"] = text, self._clock()
        self._publish({"role": "agent", "text": text, "speaker": self._speaker(sid),
                       "id": st["id"], "t": st["t"], "final": False})

    def final(self, sid: str | None) -> str | None:
        """Final kommt: id der schon gezeigten Zwischenfassung (oder None) und Ende."""
        if not sid:
            return None
        self._closed.add(sid)
        if len(self._closed) > 200:
            self._closed = {sid}
        st = self._st.pop(sid, None)
        if st is None:
            return None
        self._cancel(st)
        return st["id"] if st["sent"] else None

    def done(self, sid: str, interrupted: bool = False) -> None:
        """Ausgabe vorbei ohne Final: Zeile schließen, damit sie nicht als Zwischenfassung
        stehen bleibt. Abgebrochen (livekit hatte kein gesprochenes Stück, Produktentscheidung 20.10.):
        nicht den vorauslaufenden LLM-Text als final setzen, sondern leer und `interrupted`,
        die Seite markiert die Zeile als abgebrochen."""
        st = self._st.pop(sid, None)
        self._closed.add(sid)
        if st is None:
            return
        self._cancel(st)
        if st["sent"] and not st["skip"]:
            cut = {"interrupted": True} if interrupted else {}
            self._publish({"role": "agent", "text": "" if interrupted else st["sent"],
                           "speaker": self._speaker(sid), "id": st["id"], "t": st["t"], "final": True,
                           **cut})

    @staticmethod
    def _cancel(st: dict) -> None:
        tm = st.get("timer")
        st["timer"] = None
        if tm is not None:
            with contextlib.suppress(Exception):
                tm.cancel()


def human_identities(room: Any) -> list[str]:
    """Menschen im Raum (Zwischenfassungen des Nutzer-Transkripts gehen nur an sie)."""
    return [p.identity for p in getattr(room, "remote_participants", {}).values() if is_human(p)]


def operator_identities(room: Any) -> list[str]:
    """Alle anderen im Raum (Operator-Agenten, Bridge, CLI): Live-Nutzer-Turn vorab."""
    return [p.identity for p in getattr(room, "remote_participants", {}).values() if not is_human(p)]


# Eine Quelle für Entrypoint und tests/e2e/reload_keeps_call.py.
ROOM_OPTIONS_KW = {"close_on_disconnect": False, "delete_room_on_close": False}


def _has_mic(p: Any) -> bool:
    """Teilnehmer hat eine Audio-Spur veröffentlicht (nicht stumm geschaltet zählt egal)."""
    for pub in (getattr(p, "track_publications", None) or {}).values():
        if getattr(pub, "kind", None) in (rtc.TrackKind.KIND_AUDIO, 1):
            return True
    return False


def relink_room_io(session: Any, room: Any, participant: Any) -> bool:
    """Mensch tritt (wieder) bei und RoomIO hängt an niemandem bzw. an einem, der weg ist
    (Reload mit neuer Identität): Audio-Eingang + Transkription auf ihn umhängen.
    Gleiche Identität verknüpft RoomIO selbst; set_participant ist dann ein No-op.
    Mikro blockiert (P0 10.10.): hängt RoomIO an einem Menschen ohne Audio-Spur (nur
    zuhören, z. B. eingebettetes Pane) und ein anderer Mensch veröffentlicht ein Mikro
    (derselbe Raum im Browser geöffnet), wird auf ihn umgehängt, damit Delta ihn hört."""
    rio = getattr(session, "_room_io", None)
    if rio is None or not is_human(participant):
        return False
    linked = rio.linked_participant
    if linked is not None and linked.identity == participant.identity:
        return False
    if linked is not None and linked.identity in room.remote_participants:
        cur = room.remote_participants[linked.identity]
        # Bridge/MCP-Agent (LiveKit STANDARD wie ein Browser, Live-Fund 22.10.): RoomIO darf nie
        # an ihm hängen bleiben, sobald ein Mensch da ist, auch wenn dessen Mikro noch fehlt
        if is_human(cur) and (_has_mic(cur) or not _has_mic(participant)):
            return False
    rio.set_participant(participant.identity)
    logger.info("room_io relinked to returning human %s", participant.identity)
    return True


def _is_phone_leg(p: Any) -> bool:
    """Telefon-Teilnehmer aus call_me (billing/sip_dialer.py, LiveKit kind SIP)."""
    return getattr(p, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_SIP


def _hearable(p: Any) -> bool:
    """Mensch mit Mikro, das gerade Ton liefert: Spur nicht stumm, nicht vh.mic_muted/vh.away."""
    from .humanstate import ATTR_AWAY, ATTR_MIC

    attrs = getattr(p, "attributes", None) or {}
    if str(attrs.get(ATTR_MIC) or "") == "1" or str(attrs.get(ATTR_AWAY) or "") == "1":
        return False
    for pub in (getattr(p, "track_publications", None) or {}).values():
        if getattr(pub, "kind", None) in (rtc.TrackKind.KIND_AUDIO, 1) and not getattr(pub, "muted", False):
            return True
    return False


def follow_live_input(session: Any, room: Any) -> bool:
    """call_me-Telefon im selben Raum wie der Web-Call (Vorfall 20.10. brisk-drift-amber-7U9D:
    Browser stumm, Telefon nie Eingang -> nichts transkribiert). RoomIO hört genau einen
    Menschen; welcher es ist, folgt dem Mikro, das gerade Ton liefert:
      - verknüpfter Browser-Mensch hörbar: bleibt (das Telefon nimmt dem Web-Call nie die STT)
      - verknüpfter Browser-Mensch stumm: auf das Telefon, wenn es hörbar ist
      - Telefon verknüpft: zurück auf den ersten hörbaren Browser-Menschen
      - niemand (mehr) verknüpft, z. B. aufgelegt: Browser-Mensch mit Mikro (auch stumm,
        Entmuten wirkt dann sofort), sonst das Telefon (Anruf ohne Web-Call)
    Ohne Telefon im Raum ändert sich nichts gegenüber relink_room_io."""
    rio = getattr(session, "_room_io", None)
    if rio is None:
        return False
    people = [p for p in (getattr(room, "remote_participants", None) or {}).values() if is_human(p)]
    browsers = [p for p in people if not _is_phone_leg(p)]
    phones = [p for p in people if _is_phone_leg(p)]
    linked = getattr(rio, "linked_participant", None)
    cur = next((p for p in people if p.identity == getattr(linked, "identity", None)), None)
    target = None
    if cur is None:
        target = (next((p for p in browsers if _hearable(p)), None)
                  or next((p for p in browsers if _has_mic(p)), None)
                  or next((p for p in phones if _hearable(p)), None))
    elif _is_phone_leg(cur):
        target = next((p for p in browsers if _hearable(p)), None)
    elif not _hearable(cur):
        target = next((p for p in phones if _hearable(p)), None)
    if target is None or (cur is not None and target.identity == cur.identity):
        return False
    rio.set_participant(target.identity)
    logger.info("room_io input -> %s (%s)", target.identity, "phone" if _is_phone_leg(target) else "web")
    return True


def prewarm_process(_proc: Any) -> None:
    """Job-Prozess vorwärmen: Google-Importe (genai 1,4 s) nicht erst im Call."""
    t0 = time.perf_counter()
    preload_modules()
    logger.info("prewarm: google modules loaded in %.0f ms", (time.perf_counter() - t0) * 1000)
    # Kosten-Ledger: 'running'-Zeilen hart beendeter Jobs (Deploy-SIGKILL) als killed schließen.
    from .billing import ledger as ledger_mod

    ledger_mod.close_stale_throttled(force=True)


async def request_job(req: Any) -> None:
    """Job annehmen oder ablehnen. Einzige Regel (abnahme_role.worker_may_take, Sicherheitsblick Team 07.12.):
    Räume der Abnahme (Präfix abn-) gehen nur an den Abnahme-Worker, und der nimmt nur solche. Ein
    Abnahme-Raum beim echten Worker schriebe in den echten Zustand; ein echter Raum beim Abnahme-Worker liefe
    auf der Kopie. Alles andere wie bisher (annehmen)."""
    from . import abnahme_role  # noqa: PLC0415

    await abnahme_role.request_job(req)


def build_worker_options() -> WorkerOptions:
    """Factory exposed for unit tests. Prod-Optionen (Drain, Last, Idle) aus procctl."""
    return WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm_process, request_fnc=request_job,
                         agent_name=AGENT_NAME, **procctl.worker_option_kwargs())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    server = AgentServer.from_server_options(build_worker_options())
    server.on("worker_registered", procctl.notify_ready)  # Type=notify: READY erst nach Registrierung
    cli.run_app(server)


if __name__ == "__main__":
    main()
