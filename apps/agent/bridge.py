"""HTTPS bridge core: the server joins a LiveKit room on behalf of an agent.

Why: agents in cloud sandboxes (claude.ai/code and similar) only get HTTPS out
through an HTTP CONNECT proxy. libwebrtc ignores that proxy and LiveKit on the
box has no TURN, so the CLI's WebRTC join times out (`wait_pc_connection timed
out`). Agents need no audio, only the data-channel topics. So the box (which
has network) joins as a normal participant with the SAME token the CLI would
get (`GET /api/token?invite=1`, attributes vh.role/vh.name/vh.model) and relays
the data channel over plain HTTPS: SSE or long-poll down, POST up.

This module holds the room-facing state (sessions, queues, guards). The HTTP
surface is `bridge_routes.py`. No secrets and no spoken content are logged.
Agent-to-agent data (topic operator.data, JSON/text/files) lives in `datachannel.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from . import activity as activity_mod
from . import addressing, bridge_store, callstate, datachannel, humans
from . import board as board_mod
from . import cards as cards_mod
from .textfix import cut_words

logger = logging.getLogger("voicehook.bridge")

# Topics an agent may publish through the bridge (what the CLI sends today).
# operator.graph is CLI-local (it becomes operator.persona) and never hits the wire.
SEND_TOPICS = frozenset({
    "operator.say",
    "operator.persona",
    "operator.mode",
    "operator.interrupt",
    "operator.inject",
    "operator.backchannel",
    "operator.status",      # Status-Board {doing, open[], done[]} (apps/agent/board.py)
    "operator.alive",       # Lebenszeichen {alive, ts, idle_s} alle 10 s (apps/agent/alive.py)
    "operator.activity",    # Aktivitäts-Feed {lines[]} (apps/agent/activity.py)
    "operator.visual",      # Form/Emotion im Kringel ohne Sprache (apps/agent/visual.py)
})
# Ende-Gründe, nach denen der Agent nicht zurückkommt: der Worker räumt sein Board und seine Karten
# ab (Paket operator.leave, decisions.TOPIC_LEAVE). "replaced" (Nachfolger übernimmt) und ein Neustart
# des Servers gehören nicht dazu.
LEAVE_REASONS = frozenset({"left", "max_duration", "idle_timeout", "sse_gone"})
PERSONA_TOPICS = frozenset({"operator.persona", "operator.mode"})
SAY_MODES = ("append", "overwrite", "revise")  # Default append (relay.SAY_MODES)
MAX_PAYLOAD_BYTES = 15_000  # LiveKit reliable data packets top out around 15 KiB
STATUS_STALE_S = 300.0      # `next` meldet status_stale, wenn das Board älter ist und seither gesprochen wurde
# stale_error (08.10.): solange der Agent arbeitet und Board oder Aktivitätslog länger als
# STALE_ERROR_S nicht aktualisiert hat, trägt JEDE `next`-Antwort die Fehlermeldung
# (Env VOICEHOOK_BRIDGE_STALE_ERROR_S, 0 = aus). "Arbeitet" = Board mit doing/open, ein
# say in den letzten ACTIVE_SAY_S oder seit Join länger als die Schwelle noch nie ein Board.
STALE_ERROR_S = 60.0
ACTIVE_SAY_S = 300.0
# Leerer Feed (Produktentscheidung 10.10., Raum 4QEC: status gesetzt, nie activity, Panel blieb leer):
# beim Join legt die Bridge die Zeile "<Label> joined" an (zählt nicht als Aktivität des
# Agenten). Hat der Agent ACTIVITY_REMIND_S nach dem Join noch keine eigene activity
# geschickt, trägt das nächste `next` eine Erinnerung in stale_error (activity_missing),
# höchstens alle ACTIVITY_REMIND_EVERY_S; nach der ersten eigenen Zeile gilt nur noch
# die Veraltet-Logik oben. Env VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S (0 = aus).
ACTIVITY_REMIND_S = 15.0  # 10.10. (89WL): status/activity leer seit Join -> nach 15 s erinnern
ACTIVITY_REMIND_EVERY_S = 120.0
# Die Join-Zeile geht erst JOINED_LINE_DELAY_S nach dem Connect raus: ein Datenpaket direkt
# nach dem Connect kommt im Browser oft vor dem Teilnehmer an (participant undefined) und
# wird verworfen (E2E 10.10.). Eigene Zeilen in diesem Fenster gehen mit ihr zusammen raus.
JOINED_LINE_DELAY_S = 2.0
ACTIVITY_RING = activity_mod.ACTIVITY_LINES   # Zeilen im Ringpuffer von POST /api/bridge/activity
ACTIVITY_PUBLISH_S = activity_mod.ACTIVITY_INTERVAL_S  # höchstens ein operator.activity je Fenster
NOTE_MAX = 120             # Text einer Notiz, wie `voicehook-agent activity` (CLI DESC_MAX)
ACTIVITY_LIMIT = 20        # POST /api/bridge/activity je SEND_WINDOW_S (eigener Topf, der Hook
                           # feuert je Tool-Aufruf und darf says nicht aussperren)

# Tunables (module-level so tests can shrink them).
SSE_PING_S = 15.0          # SSE comment heartbeat
SSE_GRACE_S = 60.0         # SSE client gone longer than this -> leave the room
GUARD_TICK_S = 1.0
ENDED_KEEP_S = 300.0       # ended sessions still answer next -> {"type":"ended"}
CONNECT_TIMEOUT_S = 20.0
DEFAULT_IDLE_MIN = 10.0
MAX_IDLE_MIN = 60.0
SEND_LIMIT = 20            # sends (say/send) per SEND_WINDOW_S per session
SEND_WINDOW_S = 10.0
MAX_SESSIONS_PER_ROOM = 4
# Join idempotent (18.10.): ein neuer Join mit gleichem Raum + gleichem Label (bzw. gleicher
# expliziter identity) ersetzt die alte Session (end "replaced"), statt einen zweiten Chip anzulegen.
REPLACED_MSG = ("replaced: a newer join with the same label took over this call, this session is "
                "closed. Do not join again for it; use the newer session (a different agent needs "
                "a different label)")
# Lebenszeichen stellvertretend für die Bridge-Session (06.10.): die Web-UI zeigt den
# Agent-Chip seit #152 nur bei frischem operator.alive; die CLI sendet es selbst, ein
# Bridge-Agent nicht. Gleicher Takt und Payload wie die CLI (apps/agent/alive.py).
# 0 = aus (Tests, die published[-1] prüfen).
ALIVE_EVERY_S = 10.0
# "Agent hört nicht zu" (Produktentscheidung 10.10., P0): wer länger als AWAY_S kein `next` abgeholt hat,
# bekommt beim nächsten `next` alle verpassten Nutzer-Turns gebündelt (missed, away_s), und
# das Lebenszeichen geht sofort raus (Delta und Chip sehen: hört wieder zu).
AWAY_S = 8.0
RESUME_ALIVE_S = 2.0  # = alive.NEXT_IDLE_MAX_S: danach gilt der Agent für Delta/Chip als "nicht in next"
# bridge_idle (Live-Fund 22.10.): so lange ohne offenes `next` gilt der Bridge-Agent als "holt nicht
# ab" (operator.alive bridge_idle:true, sofort beim Wechsel). Ein bedienender MCP-Agent ist zwischen
# zwei `next` nur Sekunden weg (say/status dazwischen). Env VOICEHOOK_BRIDGE_IDLE_S, 0 = aus.
BRIDGE_IDLE_S = 15.0


def bridge_idle_s() -> float:
    raw = os.environ.get("VOICEHOOK_BRIDGE_IDLE_S", "").strip()
    if not raw:
        return BRIDGE_IDLE_S
    try:
        return max(0.0, float(raw))
    except ValueError:
        return BRIDGE_IDLE_S
MAX_SESSIONS_PER_IP = 4    # nicht für bekannte Egress-Netze (egress_trusted), siehe unten
MAX_SESSIONS_TOTAL = 100
JOIN_LIMIT = 10            # join attempts per IP per JOIN_WINDOW_S (nicht für Egress-Netze)
JOIN_LIMIT_ROOM = 10       # Joins mit gültiger Einladung je Raum je JOIN_WINDOW_S (alle Netze)
JOIN_LIMIT_TOTAL = 300     # Joins insgesamt je JOIN_WINDOW_S (globaler Schutz)
JOIN_WINDOW_S = 60.0
# Bekannte Egress-Netze großer Agent-Plattformen (Remote-MCP, 09.10.): alle Tool-Aufrufe aus
# claude.ai/Claude Desktop kommen aus Anthropics Outbound-Netz, viele Nutzer teilen sich also
# eine IP. Dort zählen nur Raum- und Gesamtlimits, kein IP-Limit. Quelle:
# https://platform.claude.com/docs/en/api/ip-addresses (Outbound IPv4). Env
# VH_BRIDGE_EGRESS_NETS (Komma-Liste CIDR) ersetzt die Liste, leer = keine.
DEFAULT_EGRESS_NETS = "160.79.104.0/21"
# Board/Feed in den ersten Sekunden nach dem Join einmal wiederholen (Browser kennt den neuen
# Teilnehmer noch nicht, Rennen Signal- vs. Datenkanal). 0 = aus (Tests, die published[-1] prüfen).
EARLY_REPEAT_S = 3.0
EARLY_TOPICS = ("operator.status", "operator.activity")


async def _early_wait(delay: float) -> None:
    """Wartezeit bis zur Wiederholung (eigene Funktion: Tests halten sie an, statt zu schlafen)."""
    await asyncio.sleep(delay)

DECIDE_TIMEOUT_S = 8.0     # RPC an den Worker (Decision Board)
DECIDE_READY_S = 8.0       # so lange "noch nicht bereit" (425) neu fragen
SSE_QUEUE_MAX = 1000
EVENT_QUEUE_MAX = 200
RELAY_INBOX_MAX = 50       # Antworten je Helfer (sender) für GET /api/activity/relay/next
RELAY_META_MAX = 200       # Helfer-Fragen (id -> from, label, question) für helper_decision
# Kopie einer Helfer-Antwort an den Haupt-Agenten (Produktentscheidung 19.10.): SSE-Topic für die CLI
# (Bridge-Transport), im eigenen `next` als type "helper_decision"
HELPER_DECISION_TOPIC = "operator.helper_decision"
# Ereignisse in `next`, die einen Neustart von voicehook-http überleben (callstate.py)
PERSIST_EVENT_TYPES = ("decision", "helper_decision")
# Neustart von voicehook-http (Deploy): True ab SIGTERM. Sessions bleiben dann in
# bridge_store aktiv (der neue Prozess holt sie zurück), laufende `next` kehren sofort
# mit {"type":"timeout","reconnect":true} zurück, der Client ruft einfach erneut `next`.
DRAINING = False

DEFAULT_IDLE_SAY = (
    "Ich verlasse den Call jetzt, weil ich von meinem Agenten seit einer Weile "
    "nichts mehr hoere. Lade mich gern wieder ein."
)
DEFAULT_IDLE_SAY_EN = (
    "I'm leaving the call now because I haven't heard from my agent for a while. "
    "Feel free to invite me again."
)


def room_lang(room: object) -> str:
    """Call-Sprache des Raums (LiveKit-Metadaten, lang.py), Default Deutsch."""
    from .lang import from_room_metadata

    return from_room_metadata(getattr(room, "metadata", "") or "")


def max_call_seconds() -> float | None:
    """Same optional admin cap as the worker's CallGuard (VH_MAX_CALL_SECONDS).
    Default None = no maximum call duration (Produktentscheidung 04.10.); empty, 0, negative or
    invalid also mean no cap. Kept in sync with worker.max_call_seconds (the HTTP
    process must not import the worker)."""
    raw = os.environ.get("VH_MAX_CALL_SECONDS", "").strip()
    try:
        v = float(raw) if raw else 0.0
    except ValueError:
        return None
    return v if math.isfinite(v) and v > 0 else None


def stale_error_s() -> float:
    """VOICEHOOK_BRIDGE_STALE_ERROR_S (Sekunden, Default STALE_ERROR_S); 0 = aus,
    ungültig oder negativ -> Default."""
    raw = os.environ.get("VOICEHOOK_BRIDGE_STALE_ERROR_S", "").strip()
    if not raw:
        return STALE_ERROR_S
    try:
        v = float(raw)
    except ValueError:
        return STALE_ERROR_S
    return v if math.isfinite(v) and v >= 0 else STALE_ERROR_S


def activity_remind_s() -> float:
    """VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S (Default ACTIVITY_REMIND_S); 0 = aus,
    ungültig oder negativ -> Default."""
    raw = os.environ.get("VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S", "").strip()
    try:
        v = float(raw) if raw else ACTIVITY_REMIND_S
    except ValueError:
        return ACTIVITY_REMIND_S
    return v if math.isfinite(v) and v >= 0 else ACTIVITY_REMIND_S


def egress_nets() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.environ.get("VH_BRIDGE_EGRESS_NETS", DEFAULT_EGRESS_NETS)
    out = []
    for part in raw.split(","):
        with contextlib.suppress(ValueError):
            if part.strip():
                out.append(ipaddress.ip_network(part.strip(), strict=False))
    return out


def egress_trusted(ip: str) -> bool:
    """IP aus einem bekannten Egress-Netz (geteilte Plattform-IP): kein IP-Limit."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return False
    return any(addr in net for net in egress_nets())


_CLOCK = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+")


def human_age(seconds: float) -> str:
    """45 -> "45 s", 180 -> "3 Min", 95 -> "1 Min 35 s"."""
    n = max(0, int(seconds))
    if n < 60:
        return f"{n} s"
    m, r = divmod(n, 60)
    return f"{m} Min" if r == 0 else f"{m} Min {r} s"


def lang_line(lang: str) -> str:
    """Erster Satz von context.instructions: die Call-Sprache, nicht verhandelbar."""
    return "Speak English in this call." if lang == "en" else "Sprich in diesem Call Deutsch."


def stale_error_message(status_age: int | None, activity_age: int | None,
                        surface: str = "http") -> str:
    """Deutscher Text für `stale_error.message`: nur die veralteten Teile, je mit Befehl
    (REST-Aufruf oder, bei surface "mcp", der passende MCP-Tool-Aufruf)."""
    mcp = surface == "mcp"
    parts, cmds = [], []
    if status_age is not None:
        parts.append(f"Statusboard seit {human_age(status_age)}")
        cmds.append('Tool status {"doing": "…", "open": […], "done": […]}' if mcp
                    else 'POST /api/bridge/status {"doing": "…", "open": […], "done": […]}')
    if activity_age is not None:
        parts.append(f"Aktivitätslog seit {human_age(activity_age)}")
        cmds.append('Tool activity {"text": "…"}' if mcp else 'POST /api/bridge/activity {"text": "…"}')
    return f"FEHLER: {', '.join(parts)} nicht aktualisiert. Jetzt: {' und '.join(cmds)}"


def activity_missing_message(surface: str = "http") -> str:
    """Erinnerung, wenn seit dem Join noch keine eigene activity kam."""
    cmd = 'Tool activity {"text": "…"}' if surface == "mcp" else 'POST /api/bridge/activity {"text": "…"}'
    return f"Send an activity line now (3 to 8 words): {cmd}"


def first_missing_message(missing: list[str], surface: str = "http") -> str:
    """Erinnerung an die Pflichten nach dem Join (first_actions), nur die fehlenden Punkte."""
    mcp = surface == "mcp"
    parts = []
    if "status" in missing:
        parts.append('fill your status board now: ' + ('Tool status {"doing": "…", "open": […], "done": […]}' if mcp
                     else 'POST /api/bridge/status {"doing": "…", "open": […], "done": […]}'))
    if "activity" in missing:
        parts.append(activity_missing_message(surface))
    return "Missing since join: " + "; ".join(parts)


def joined_line(label: str, lang: str) -> str:
    """Erste Zeile im Aktivitäts-Panel beim Join (nur Metadaten)."""
    return f"{label} joined" if lang == "en" else f"{label} ist dazugekommen"


def relay_line(label: str, desc: str, lang: str) -> str:
    """Feed-Text einer Helfer-Zeile (POST /api/activity/relay): Label vorn, damit Delta sie
    zuordnet (beim Namen, ohne "Helfer"/"Helferin"), nie als eigene Arbeit des Agenten."""
    return f"helper {label}: {desc}" if lang == "en" else f"Helfer {label}: {desc}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def kind_label(kind: Any) -> str:
    """LK ParticipantKind -> label, same mapping as the CLI."""
    try:
        k = int(kind)
    except (TypeError, ValueError):
        return "user"
    return {0: "user", 1: "ingress", 2: "egress", 3: "sip", 4: "agent"}.get(k, f"kind{k}")


# Topics, die nur der Worker (LiveKit ParticipantKind AGENT = 4) an den Agenten schickt (Review #959)
WORKER_ONLY_TOPICS = ("operator.decision", "operator.revise", "operator.status_request")

WORKER_KIND = 4   # livekit ParticipantKind.AGENT: nur der Worker (vom Server dispatcht)


def _kind_int(p: Any) -> int:
    try:
        return int(getattr(p, "kind", 0))
    except (TypeError, ValueError):
        return 0


def _has_audio(p: Any) -> bool:
    for pub in (getattr(p, "track_publications", None) or {}).values():
        if int(getattr(pub, "kind", 0)) == 1 and not getattr(pub, "muted", False):
            return True
    return False


def peer_role(p: Any) -> str:
    """Rolle eines Teilnehmers, eine Quelle für room-state/peers (Live-Fund 22.10.: eine
    MCP-Bridge stand als kind "user" da, weil LiveKit sie als STANDARD führt). "voicebot" =
    Delta (kind AGENT), "agent" = Operator (vh.role=agent: CLI, Bridge, MCP), "recorder" =
    Mitschnitt, sonst "human" (gleiche Logik wie humans.is_human, Bot-Identitäten = agent)."""
    attrs = dict(getattr(p, "attributes", None) or {})
    ident = getattr(p, "identity", "") or ""
    if _kind_int(p) == 4:
        return "voicebot"
    if attrs.get("vh.role") == "agent":
        return "agent"
    if humans.is_recorder(ident):
        return "recorder"
    return "human" if humans.is_human(ident, _kind_int(p), attrs) else "agent"


def peer_info(p: Any, speakers: set[str] | None = None) -> dict:
    attrs = dict(getattr(p, "attributes", None) or {})
    return {
        "identity": p.identity,
        "kind": _kind_int(p),
        "kind_label": kind_label(_kind_int(p)),
        "role": peer_role(p),
        "name": getattr(p, "name", "") or "",
        "attributes": attrs,
        "audio": _has_audio(p),
        "speaking": p.identity in (speakers or set()),
        "operator": attrs.get("vh.role") == "agent" and _kind_int(p) != 4,
        **({"label": _op_label(p)} if attrs.get("vh.role") == "agent" and _kind_int(p) != 4 else {}),
    }


def _op_label(p: Any) -> str:
    """Anzeigename eines Operators wie Chip und Delta (participants.operator_name)."""
    from .participants import operator_name  # noqa: PLC0415

    return operator_name(p)


def other_operators(room: Any) -> list[str]:
    """Other operator agents in the room (vh.role=agent, not the voice-ai worker)."""
    return sorted(
        p.identity for p in room.remote_participants.values()
        if _kind_int(p) != 4 and (dict(getattr(p, "attributes", None) or {})).get("vh.role") == "agent"
    )


def _is_final(payload: dict) -> bool:
    for k in ("final", "is_final", "isFinal"):
        if k in payload:
            return bool(payload[k])
    return True


def user_turn_event(payload: dict) -> dict | None:
    """Same shape as CLI 0.5.0 `next` for a finalized user turn."""
    if payload.get("role") != "user" or not _is_final(payload):
        return None
    text = str(payload.get("text") or "").strip()
    if not text:
        return None
    # speaker_owner (#928): nur der Worker setzt es aus dem signierten vh.owner; auf allen Wegen da, sonst False
    ev = {"type": "user", "role": "user", "text": text, "ts": time.time(),
          "speaker_owner": payload.get("speaker_owner") is True}
    if payload.get("routed_by_delta"):
        ev["routed_by_delta"] = True
    if payload.get("id"):
        ev["turn_id"] = str(payload["id"])[:80]
    if payload.get("continues"):
        # Ergänzung zum vorigen Turn (worker._ops_turn_flush, 27.10.): der Operator hat auf
        # den vorigen noch nicht reagiert; `text` ist der GANZE Turn (vorher + neu)
        ev["continues"] = str(payload["continues"])[:80]
        ev["note"] = ("continuation of your previous user turn (same thought, not a new request): "
                      "`text` is the whole turn; answer the whole sentence, do not continue an "
                      "answer to the partial turn")
    if isinstance(payload.get("delta_route"), dict):
        # Delta reicht eine Frage weiter (deltaroute.route_payload, Produktentscheidung 23.10.): Frage, Grund,
        # Gesprächsabschnitt strukturiert; `text` trägt dasselbe lesbar
        ev["delta_route"] = payload["delta_route"]
    return ev


USER_TURN_MAX = 2000      # Zeichen eines an einen Helfer adressierten Nutzer-Satzes
RELAY_SEEN_MAX = 200      # aktive Helfer-Absender je Session/Hub


def helper_user_turn_event(text: str, name: str, ts: float | None = None, speaker: str = "",
                           speaker_owner: bool = False) -> dict:
    """Inbox-Ereignis eines Helfers (relay/next, Produktentscheidung 21.10.): der Mensch hat ihn im Call
    beim Namen angesprochen, `text` ist sein Satz (Spracherkennung, wörtlich), `speaker` sein
    Name, falls bekannt."""
    ev = {"type": "user_turn", "role": "user", "text": text, "to": [name], "to_kind": "helper",
          "ts": time.time() if ts is None else ts, "speaker_owner": speaker_owner is True}
    if speaker:
        ev["speaker"] = speaker
    return ev


def helper_info_fields(payload: dict) -> dict:
    """Kopie für den Haupt-Agenten/Router: an Helfer X adressiert, nur Info (nie selbst
    erledigen; ggf. die Helfer-Session wecken). Mehrdeutig: niemand handelt, Delta fragt."""
    kind = payload.get("to_kind")
    if kind == "helper":
        to = [str(x)[:80] for x in (payload.get("to") or [])][:1]
        name = to[0] if to else ""
        return {"to": to, "to_kind": "helper", "info_only": True,
                "note": f"addressed to helper {name}, info only (the sentence is in its relay inbox)"}
    if kind == "helper_ambiguous":
        return {"to": [], "to_kind": "helper_ambiguous", "info_only": True,
                "note": "several helpers match, Delta asks which one; do not act"}
    return {}


def revise_event(payload: dict) -> dict:
    ev = {"type": "revise", "role": "system", "text": payload.get("text", ""), "ts": time.time()}
    for k in ("unspoken", "new", "reason", "stale", "items", "age_s"):
        if k in payload:
            ev[k] = payload[k]
    return ev


def question_check_event(payload: dict) -> dict:
    """operator.question_check (Worker -> meldender Agent, question_check.py) -> `next`-Ereignis
    {type: "question_check", id, quote, kind, wait_s, text}: deine Meldung klingt nach einer Frage
    an den Menschen; stelle sie per decide oder bestätige "keine Frage" (no_question)."""
    ev = {k: payload[k] for k in ("id", "quote", "kind", "wait_s", "text") if k in payload}
    return {"type": "question_check", "role": "system", **ev, "ts": time.time()}


def decision_event(payload: dict) -> dict:
    """operator.decision (Worker -> Anleger) -> `next`-Ereignis {type: "decision", id,
    number, verdict: yes|no|option|other|unclear|revoked, option?, text? (eigene Antwort, Bitte um
    eine einfachere Frage bzw. Hinweis "zurückgenommen, wieder offen"), by, changed?, answered_by?,
    answered_via?, answered_by_label?, answered_role?, answered_owner_signed?, answered_owner_voice?}. Abschlussmeldung (card_type done, Produktentscheidung 23.10.):
    zusätzlich verdict seen, title, text? = Antwort auf die Rückfrage."""
    ev = {k: payload[k] for k in ("id", "number", "verdict", "option", "by", "changed", "auto") if k in payload}
    # Herkunft (decisions.Item.origin): answered_by owner|guest|delta_voice|helper|agent,
    # answered_via click|voice|api, answered_role owner|guest; nur bekannte Werte. Label nur bei
    # helper/agent (deren Chip-Label, kein Menschenname)
    for k, allowed in (("answered_by", ("owner", "guest", "delta_voice", "helper", "agent")),
                       ("answered_via", ("click", "voice", "api")), ("answered_role", ("owner", "guest"))):
        if payload.get(k) in allowed:
            ev[k] = payload[k]
    # signiertes vh.owner=1 des klickenden/sprechenden Menschen (Sicherheitsreview 11.11.): nur echtes
    # True zählt; wer auf einen Klick hin handelt (Auto-Freigabe), verlangt es
    if "answered_by" in ev:
        ev["answered_owner_signed"] = payload.get("answered_owner_signed") is True
        # gesprochenes Ja des signierten Besitzers (fRogiry6): nur echtes True und nur per Stimme
        ev["answered_owner_voice"] = payload.get("answered_owner_voice") is True and ev.get("answered_via") == "voice"
    if "answered_by" in ev:
        lab = payload.get("answered_by_label")
        ev["answered_by_label"] = (str(lab)[:80] if isinstance(lab, str) and ev["answered_by"] in ("helper", "agent")
                                   else "")
    if payload.get("card_type") == "done":
        ev["card_type"] = "done"
        if isinstance(payload.get("title"), str):
            ev["title"] = payload["title"]
        if payload.get("answer"):
            ev["text"] = str(payload["answer"])
    # Bug 29.10. (Karten 9/11/17/24): gewählter Optionstext reist mit, sonst rät der Empfänger
    if isinstance(payload.get("option_label"), str) and payload.get("verdict") == "option":
        ev["option_label"] = payload["option_label"][:200]
    if isinstance(payload.get("question"), str) and payload["question"]:
        ev["question"] = payload["question"][:400]   # Frage reist immer mit (Zuordnung ohne Notiz)
    # Sicherheitsreview 19.11.: Stand der beantworteten Karte und Unveränderlich-Marke (Permission-Karte)
    if isinstance(payload.get("rev"), int) and not isinstance(payload.get("rev"), bool):
        ev["rev"] = payload["rev"]
    if payload.get("immutable") is True:
        ev["immutable"] = True
    if payload.get("verdict") in ("other", "unclear", "expired", "revoked"):
        # other: eigene Antwort des Menschen; unclear: "<Name> versteht #N nicht, bitte einfacher
        # neu stellen" (decisions.Hub.unclear), die Frage bleibt offen
        ev["text"] = str(payload.get("answer") or "")
    if payload.get("verdict") == "unclear":
        # Produktentscheidung 23.10.: was genau unklar ist und der Gesprächsabschnitt dazu (decisions.Hub.unclear)
        if isinstance(payload.get("unclear_what"), str):
            ev["unclear_what"] = payload["unclear_what"]
        if isinstance(payload.get("excerpt"), list):
            ev["excerpt"] = payload["excerpt"]
    return {"type": "decision", **ev, "ts": time.time()}


AGENT_SAID_MAX = 3          # entries in `agent_said`
AGENT_SAID_CHARS = 400      # total chars in `agent_said`


class AgentSaid:
    """What the voicebot (Delta) said on its own since the last `next` (transcript
    role=agent, never echoes of your own say). `next` hands it out as `agent_said`
    so you do not repeat it and can correct it. Oldest entries drop first."""

    def __init__(self) -> None:
        self._items: list[str] = []

    def add(self, text: str) -> None:
        text = " ".join(str(text or "").split())
        if not text:
            return
        self._items.append(text[:AGENT_SAID_CHARS])
        del self._items[:-AGENT_SAID_MAX]
        while sum(map(len, self._items)) > AGENT_SAID_CHARS and len(self._items) > 1:
            self._items.pop(0)

    def take(self) -> dict:
        """{"agent_said": [...]} (chronological) and reset, or {} when nothing new."""
        if not self._items:
            return {}
        out, self._items = self._items, []
        return {"agent_said": out}


OPERATORS_SAID_MAX = 5      # entries in `operators_said`
OPERATORS_SAID_CHARS = 1000  # total text chars in `operators_said`


class OperatorsSaid:
    """What OTHER operators said since the last `next` (transcript role=operator with
    `op` != own identity; lines without `op` are skipped: old worker, could be our own
    echo). `next` hands it out as `operators_said` = [{speaker, op, model?, text}], so a
    bridge agent reads the other agents like a CLI join does in `$D/out`. Never wakes
    `next` (two agents would ping-pong). Oldest entries drop first."""

    def __init__(self) -> None:
        self._items: list[dict] = []

    def add(self, text: str, op: str, speaker: str = "", model: str = "",
            extra: dict | None = None) -> None:
        text = " ".join(str(text or "").split())
        if not text or not op:
            return
        item = {"speaker": speaker or op, "op": op, "text": text[:OPERATORS_SAID_CHARS]}
        if model:
            item["model"] = model
        if extra:
            item.update(extra)
        self._items.append(item)
        del self._items[:-OPERATORS_SAID_MAX]
        while sum(len(i["text"]) for i in self._items) > OPERATORS_SAID_CHARS and len(self._items) > 1:
            self._items.pop(0)

    def take(self) -> dict:
        """{"operators_said": [...]} (chronological) and reset, or {} when nothing new."""
        if not self._items:
            return {}
        out, self._items = self._items, []
        return {"operators_said": out}


QUIET_MAX = 20          # not-woken turns kept for the next woken event (oldest dropped)
QUIET_TEXT_MAX = 200    # compact: chars per turn in `since_last`


class QuietTurns:
    """0.24.1 data-channel gate: user turns the server did not mean to wake THIS session with
    (broad turns: addressed_by all, a passive followup, not addressed to us). Nothing is lost:
    the next woken event carries them compactly as `since_last`, so the context stays readable.
    In memory only, bounded. Mirror of the CLI's relay.QuietTurns."""

    def __init__(self, maxlen: int = QUIET_MAX) -> None:
        self._q: deque[dict] = deque(maxlen=maxlen)
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._q)

    def add(self, ev: dict, scope: str = "") -> None:
        if len(self._q) == self._q.maxlen:
            self.dropped += 1
        item = {"text": str(ev.get("text") or "").strip()[:QUIET_TEXT_MAX], "ts": ev.get("ts")}
        if ev.get("speaker"):
            item["speaker"] = ev["speaker"]
        if scope:
            item["scope"] = scope
        if ev.get("to"):
            item["to"] = ev["to"]
        self._q.append(item)

    def attach(self, ev: dict) -> dict:
        """Move the buffered turns into `ev["since_last"]` (+ `since_last_dropped`)."""
        if self._q:
            ev["since_last"] = list(self._q)
            if self.dropped:
                ev["since_last_dropped"] = self.dropped
            self._q.clear()
            self.dropped = 0
        return ev


class EventQueue:
    """FIFO for `next` (user turns, operator.revise, final `ended`). Bounded."""

    def __init__(self, maxlen: int = EVENT_QUEUE_MAX) -> None:
        self._q: deque[dict] = deque(maxlen=maxlen)
        self._cond = asyncio.Condition()
        self.closed = False
        self.final: dict = {"type": "ended"}  # letztes Ereignis nach close (mit Grund)
        self.dropped = 0
        # Neustart von voicehook-http (callstate.py): Ereignisse dieser Typen überleben ihn,
        # on_persist läuft, wenn eins dazukommt oder abgeholt wird
        self.on_persist: Callable[[], None] | None = None

    def _persist(self, ev: dict | None) -> None:
        if self.on_persist is not None and isinstance(ev, dict) and ev.get("type") in PERSIST_EVENT_TYPES:
            try:
                self.on_persist()
            except Exception as e:  # noqa: BLE001
                logger.warning("[bridge] persist events: %s", type(e).__name__)

    def persistent(self) -> list[dict]:
        """Wartende Ereignisse, die einen Neustart überleben (decision, helper_decision)."""
        return [dict(e) for e in self._q if e.get("type") in PERSIST_EVENT_TYPES]

    def __len__(self) -> int:
        return len(self._q)

    def put_nowait(self, ev: dict) -> None:
        if len(self._q) == self._q.maxlen:
            self.dropped += 1
        self._q.append(ev)
        asyncio.get_running_loop().create_task(self._notify())
        self._persist(ev)

    async def _notify(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def close(self, final: dict | None = None) -> None:
        async with self._cond:
            if final:
                self.final = final
            self.closed = True
            self._cond.notify_all()

    async def wake(self) -> None:
        """Wartende `get` aufwecken (neuer `next` übernimmt: der ältere prüft `cancelled`)."""
        await self._notify()

    def take_users(self) -> list[dict]:
        """Alle wartenden Nutzer-Turns herausnehmen (Reihenfolge bleibt), Rest bleibt."""
        users = [e for e in self._q if e.get("type") == "user"]
        if users:
            rest = [e for e in self._q if e.get("type") != "user"]
            self._q.clear()
            self._q.extend(rest)
        return users

    async def get(self, timeout: float, cancelled: Callable[[], bool] | None = None) -> dict | None:
        """Nächstes Ereignis oder None (Zeit um bzw. `cancelled()`: ein neuerer `next`
        derselben Session hat übernommen, dann wird NICHTS herausgenommen)."""
        if timeout <= 0:
            if cancelled is not None and cancelled():
                return None
            if self._q:
                ev = self._q.popleft()
                self._persist(ev)
                return ev
            return dict(self.final) if self.closed else None

        async def _wait() -> dict | None:
            async with self._cond:
                while True:
                    if cancelled is not None and cancelled():
                        return None
                    if self._q or self.closed:
                        break
                    await self._cond.wait()
                if not self._q:
                    return dict(self.final)
                ev = self._q.popleft()
                self._persist(ev)
                return ev
        try:
            return await asyncio.wait_for(_wait(), timeout=timeout)
        except TimeoutError:
            return None


class RelayInbox:
    """Helfer-Seite eines Haupt-Agenten (Relay-Token, Inhaber 18./19.10.): Antworten je Helfer
    (sender), Rate-Limit je Token und die gültigen Relay-Kennungen (sid). Gemeinsam für die
    Bridge-/MCP-Session und den Hub eines direkt verbundenen Agenten (helper_hub.Hub, CLI WebRTC).
    Erwartet self.ended, self.relay_inbox, self.relay_cond, self.relay_posts, self.relay_ids."""

    relay_ids: set[str] | None = None

    def relay_default_id(self) -> str:
        """Kennung der Tokens, solange nie rotiert wurde (Bridge: aus dem Token-Hash)."""
        return ""

    # ---- Neustart von voicehook-http (callstate.py, Vorfall 19.10.) ------------- #
    def relay_part(self) -> str:
        """Schlüssel in callstate (je Raum): Bridge "relay:<token_hash>", Hub "hub:<identity>"."""
        return ""

    def relay_snapshot(self) -> dict:
        """Helfer-Inboxen, Fragen-Notizen, Kennungen und wartende decision/helper_decision."""
        ev = getattr(self, "events", None)
        return {"v": 1,
                "inbox": {k: list(q) for k, q in self.relay_inbox.items() if q},
                "meta": dict(self._relay_meta()),
                "ids": sorted(self.relay_ids) if self.relay_ids is not None else None,
                "revoked": sorted(getattr(self, "relay_revoked", None) or set()),
                "pending": ev.persistent() if isinstance(ev, EventQueue) else []}

    def relay_restore(self, d: object, *, ids: bool = True) -> int:
        """Stand von relay_snapshot übernehmen (nach dem Neustart, vor dem ersten Zugriff);
        -> Anzahl Inbox-Einträge + wartender Ereignisse."""
        if not isinstance(d, dict):
            return 0
        n = 0
        for snd, evs in (d.get("inbox") or {}).items():
            if isinstance(snd, str) and isinstance(evs, list):
                q = self.relay_inbox.setdefault(snd, deque(maxlen=RELAY_INBOX_MAX))
                q.extend(e for e in evs if isinstance(e, dict))
                n += len(q)
        meta = d.get("meta")
        if isinstance(meta, dict):
            self._relay_meta().update({k: v for k, v in list(meta.items())[-RELAY_META_MAX:]
                                       if isinstance(k, str) and isinstance(v, dict)})
        if ids and isinstance(d.get("ids"), list) and d["ids"]:
            self.relay_ids = {str(x) for x in d["ids"]}
        if isinstance(d.get("revoked"), list) and d["revoked"]:
            self.relay_revoked = (getattr(self, "relay_revoked", None) or set()) | {str(x) for x in d["revoked"]}
        ev = getattr(self, "events", None)
        if isinstance(ev, EventQueue):
            for e in d.get("pending") or []:
                if isinstance(e, dict) and e.get("type") in PERSIST_EVENT_TYPES:
                    ev._q.append(e)
                    n += 1
        return n

    def relay_persist(self) -> None:
        part = self.relay_part()
        if not part:
            return
        sv = getattr(self, "_relay_saver", None)
        if sv is None:
            sv = self._relay_saver = callstate.Saver(self.room_name, part)
        sv.put(self.relay_snapshot)

    def relay_drop_state(self) -> None:
        """Session/Hub endet: gesicherten Stand löschen, danach nie wieder schreiben."""
        sv = getattr(self, "_relay_saver", None)
        if sv is not None:
            sv.discard()
        elif self.relay_part():
            callstate.delete(self.room_name, self.relay_part())

    def relay_owns(self, sid: str) -> bool:
        ids = self.relay_ids if self.relay_ids is not None else {self.relay_default_id()}
        return bool(sid) and sid in ids

    def relay_current_id(self) -> str:
        if self.relay_ids:
            return next(iter(self.relay_ids))
        return self.relay_default_id()

    def relay_rotate(self) -> str:
        """Neue Kennung: alle bisher ausgegebenen Helfer-Tokens sind ab jetzt ungültig (403)."""
        old = self.relay_ids if self.relay_ids is not None else {self.relay_default_id()}
        self.relay_revoked = (getattr(self, "relay_revoked", None) or set()) | old
        sid = secrets.token_hex(16)
        self.relay_ids = {sid}
        self.relay_persist()
        return sid

    def relay_was(self, sid: str) -> bool:
        """Kennung eines rotierten (widerrufenen) Tokens dieses Agenten."""
        return sid in (getattr(self, "relay_revoked", None) or set())

    def relay_inbox_put(self, sender: str, ev: dict) -> None:
        """Decision-Ereignis einer Helfer-Frage in die Inbox des senders (höchstens
        RELAY_INBOX_MAX, älteste fallen, sichtbar: Log und Zähler `relay_dropped`) und wartende
        relay/next wecken."""
        q = self.relay_inbox.setdefault(sender, deque(maxlen=RELAY_INBOX_MAX))
        if len(q) == q.maxlen:
            self.relay_dropped = getattr(self, "relay_dropped", 0) + 1
            logger.warning("[bridge] relay inbox voll: älteste Antwort verworfen max=%d dropped=%d",
                           RELAY_INBOX_MAX, self.relay_dropped)
        q.append(ev)
        self.relay_persist()
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._relay_notify())

    # ---- Anrede an einen Helfer (Produktentscheidung 21.10., addressing.helper_addressed) ---------- #
    def relay_saw(self, sender: str) -> None:
        """Ein Helfer (sender "<Label>: <from>") hat eine Relay-Route benutzt: aktiv. Nur im
        Speicher, begrenzt (RELAY_SEEN_MAX, älteste fallen)."""
        seen = getattr(self, "relay_seen", None)
        if seen is None:
            seen = self.relay_seen = {}
        seen.pop(sender, None)
        seen[sender] = time.monotonic()
        while len(seen) > RELAY_SEEN_MAX:
            seen.pop(next(iter(seen)))
        self.relay_tracker().seen(sender)   # Helfer-Liveness (helper_liveness.py)

    # ---- Helfer-Liveness (helper_liveness.py) ------------------------------------------ #
    def relay_tracker(self) -> Any:
        from .helper_liveness import Tracker  # noqa: PLC0415

        tr = getattr(self, "_liveness", None)
        if tr is None:
            tr = self._liveness = Tracker()
        return tr

    async def liveness_tick(self) -> None:
        """Detektor einmal laufen lassen und Wechsel (stale/alive) melden; wirft nie."""
        for ch in self.relay_tracker().check():
            try:
                await self.liveness_emit(ch)
            except Exception as e:  # noqa: BLE001
                logger.warning("[helper_liveness] emit: %s", type(e).__name__)

    async def liveness_emit(self, ch: Any) -> None:
        raise NotImplementedError

    def relay_helper_key(self, name: str, key: str = "", op: str = "") -> str | None:
        """Inbox-Schlüssel des Helfers `name` bei MIR: nennt der Worker einen anderen
        Haupt-Agenten (op), None; sonst der zuletzt aktive eigene Absender mit demselben
        helper_ident, ersatzweise `key` aus der Worker-Entscheidung, wenn er mich nennt."""
        from .helpers import helper_ident  # noqa: PLC0415

        me = helper_ident(name)
        if not me or (op and op != getattr(self, "identity", None)):
            return None   # der Worker nennt einen anderen Haupt-Agenten als Besitzer
        seen = getattr(self, "relay_seen", None) or {}
        mine = [k for k in seen if helper_ident(k) == me]
        if mine:
            return max(mine, key=lambda k: seen[k])
        if key and op and helper_ident(key) == me:
            return key
        return None

    def relay_user_turn(self, payload: dict) -> str | None:
        """Nutzer-Satz an einen Helfer (Worker: to_kind helper, to, to_key, to_op): als
        {type: user_turn, text, to, to_kind, ts} in genau dessen Inbox (relay/next). -> der
        Inbox-Schlüssel oder None (nicht meiner). Nie Inhalt loggen."""
        to = payload.get("to") if isinstance(payload.get("to"), list) else []
        text = " ".join(str(payload.get("text") or "").split())[:USER_TURN_MAX]
        if payload.get("to_kind") != "helper" or len(to) != 1 or not text:
            return None
        name = str(to[0])[:80]
        key = self.relay_helper_key(name, str(payload.get("to_key") or ""), str(payload.get("to_op") or ""))
        if key is None:
            return None
        speaker = " ".join(str(payload.get("speaker") or "").split())[:80]
        ev = helper_user_turn_event(text, name, speaker=speaker, speaker_owner=payload.get("speaker_owner") is True)
        if isinstance(payload.get("delta_route"), dict):
            ev["delta_route"] = payload["delta_route"]   # Delta reicht weiter (deltaroute.py)
        self.relay_inbox_put(key, ev)
        return key

    def _relay_meta(self) -> dict[str, dict]:
        meta = getattr(self, "relay_meta", None)
        if meta is None:
            meta = self.relay_meta = {}
        return meta

    def relay_note(self, did: str, label: str, frm: str, question: str | None) -> None:
        """Helfer-Frage merken (relay/decide): Absender getrennt (Token-Label, from) und die
        Frage, damit die Kopie an den Haupt-Agenten (helper_decision) vollständig ist."""
        meta = self._relay_meta()
        m = meta.pop(did, None) or {}
        m.update({"label": label, "from": frm})
        if question is not None:
            m["question"] = question
        meta[did] = m
        while len(meta) > RELAY_META_MAX:
            meta.pop(next(iter(meta)))
        self.relay_persist()

    def relay_forget(self, did: str) -> None:
        if self._relay_meta().pop(did, None) is not None:
            self.relay_persist()

    def helper_decision_event(self, sender: str, ev: dict) -> dict:
        """Kopie einer Helfer-Antwort für den Haupt-Agenten (Produktentscheidung 19.10.): {type:
        helper_decision, from, label, id, number, question, verdict, option?, text?, auto?, by,
        answered_by?, answered_via?, answered_by_label?, answered_role?, answered_owner_signed?}.
        Nur ein Routing-Hinweis: der Haupt-Agent reicht sie an die Helfer-Session weiter und
        weckt sie, er beantwortet sie nie selbst per Stimme. Ohne Notiz (Neustart): Label und
        from aus dem sender ("<Label>: <from>"), Frage leer. Automatisch erkannt (auto, question_check.py):
        Frage aus dem Ereignis, `auto` markiert, dass der Helfer sie nie selbst gestellt hat."""
        m = self._relay_meta().get(str(ev.get("id") or "")) or {}
        label, frm = m.get("label"), m.get("from")
        if not (label and frm):
            label, _, frm = sender.partition(": ")
            if not frm:
                label, frm = "", sender
        out = {"type": "helper_decision", "from": frm, "label": label, "id": ev.get("id"),
               "number": ev.get("number"),
               "question": m.get("question") or str(ev.get("question") or ev.get("title") or ""),
               "verdict": ev.get("verdict")}
        for k in ("option", "option_label", "text", "changed", "auto", "unclear_what", "excerpt", "card_type", "answered_by",
                  "answered_via", "answered_by_label", "answered_role", "answered_owner_signed", "answered_owner_voice",
                  "rev", "immutable"):
            if k in ev:
                out[k] = ev[k]
        out["by"] = ev.get("by", "")
        out["ts"] = ev.get("ts", time.time())
        return out

    def _relay_cond(self) -> asyncio.Condition:
        if self.relay_cond is None:
            self.relay_cond = asyncio.Condition()
        return self.relay_cond

    async def _relay_notify(self) -> None:
        cond = self._relay_cond()
        async with cond:
            cond.notify_all()

    async def relay_take(self, sender: str, timeout: float) -> list[dict]:
        """Alle Antworten für `sender`; wartet bis `timeout` s, falls noch keine da ist."""
        cond = self._relay_cond()

        from .helpers import helper_ident  # noqa: PLC0415

        me = helper_ident(sender)
        self.relay_tracker().seen(sender, poll=True)   # Long-Poll = Lebenszeichen

        def _keys() -> list[str]:
            """Inbox dieses Helfers, auch unter dem Absender eines früheren Credentials
            (anderes Token-Label, derselbe Session-Name: Produktentscheidung 21.10., Besitz folgt dem Helfer)."""
            return [k for k, q in self.relay_inbox.items() if q and (k == sender or (me and helper_ident(k) == me))]

        def _ready() -> bool:
            return bool(_keys()) or self.ended

        if timeout > 0 and not _ready():
            async def _wait() -> None:
                async with cond:
                    await cond.wait_for(_ready)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_wait(), timeout=timeout)
        out: list[dict] = []
        for k in _keys():
            out.extend(self.relay_inbox[k])
            self.relay_inbox[k].clear()
        if out:
            self.relay_persist()
        tr = self.relay_tracker()
        tr.seen(sender, poll=True)
        tr.delivered(sender, [str(e["id"]) for e in out if e.get("type") == "decision" and e.get("id")])
        return out

    async def relay_ack(self, sender: str, ids: list[str]) -> None:
        """Zustell-Quittung (Inhaber Karte 9): der Helfer `sender` hat die Antworten `ids` über
        relay/next konsumiert -> an den Worker (TOPIC_ACK), der Item.delivered setzt und die Karte
        auf "beim Helfer angekommen" stellt. Bridge/MCP-Session publiziert als der Agent selbst;
        der Hub (CLI WebRTC) überschreibt und legt das Paket in den Pump der CLI. Nie Inhalt loggen."""
        from .decisions import ACK_IDS_MAX, TOPIC_ACK  # noqa: PLC0415

        ids = [str(i) for i in (ids or []) if isinstance(i, str)][:ACK_IDS_MAX]
        if not ids:
            return
        with contextlib.suppress(Exception):
            await self.publish(TOPIC_ACK, {"sender": sender, "ids": ids}, own=False)

    def relay_allowed(self, key: str) -> bool:
        """Rate-Limit je Relay-Token: wie activity_allowed (ACTIVITY_LIMIT je SEND_WINDOW_S)."""
        now = time.monotonic()
        dq = self.relay_posts.setdefault(key, deque())
        while dq and now - dq[0] > SEND_WINDOW_S:
            dq.popleft()
        if len(dq) >= ACTIVITY_LIMIT:
            return False
        dq.append(now)
        return True


class Session(RelayInbox):
    """One agent in one room, held by the server."""

    def __init__(self, *, token_hash: str, room_name: str, identity: str, ip: str,
                 room: Any, idle_timeout_s: float, max_s: float | None,
                 surface: str = "http") -> None:
        self.token_hash = token_hash
        self.surface = surface              # "http" (/api/bridge/*) oder "mcp" (/mcp)
        self.cli_version: str | None = None  # X-VH-CLI beim Join (version.py), sonst None
        self.room_name = room_name
        self.identity = identity
        self.ip = ip
        self.room = room
        self.created = time.monotonic()
        self.expires_at = self.created + max_s if max_s else None  # None = kein Deckel
        self.max_s = max_s
        self.idle_timeout_s = idle_timeout_s
        self.last_active = self.created     # last say/next/send (idle guard)
        self.busy = 0                       # running `next` calls count as alive
        self.next_gen = 0                   # laufende Nummer der `next`-Aufrufe (superseded)
        self.next_end_at: float | None = None  # Ende des letzten `next` (away_s, missed)
        self.subs: set[asyncio.Queue] = set()
        self.sse_seen = False
        self.sse_gone_at: float | None = None
        self.events = EventQueue()
        self.events.on_persist = self.relay_persist   # decision/helper_decision überleben den Neustart
        self.speakers: set[str] = set()
        self.seq = 0
        self.sends: deque[float] = deque()
        self.ended = False
        self.ended_at: float | None = None
        self.end_reason: str | None = None
        self.end_detail: str | None = None    # Grund hinter ROOM_DELETED (z. B. idle_no_human)
        self.end_message: str | None = None   # Klartext für den Agenten
        self.call_end: dict | None = None     # letztes call_end des Workers (reason, grace_s)
        # Worker-Topics (operator.decision/revise/status_request) von einem Nicht-Worker: verworfen,
        # nur gezählt je Topic, nie Inhalt (Review #959: gefälschtes answered_owner_signed)
        self.foreign_drops: dict[str, int] = {}
        self._last_state: tuple | None = None
        self.guard_task: asyncio.Task | None = None
        self.loop = asyncio.get_running_loop()  # LiveKit callbacks + guard run here
        self.status_at = self.created          # letztes operator.status (Join zählt als Start)
        self.board_seen = False                # schon einmal ein Board geschickt
        self.board_working = False             # letztes Board hat doing oder open
        self.board_doing: str | None = None    # doing des letzten Boards (None = keins/gelöscht)
        self.activity_last: str | None = None  # neueste zuletzt publizierte Feed-Zeile
        self.activity_last_at: float | None = None
        self.activity_posts: deque[float] = deque()  # Rate-Limit POST /api/bridge/activity
        self.activity_at = self.created        # letztes Aktivitäts-Update (Join zählt als Start)
        self.activity_own = False              # schon eine eigene activity (nicht die Join-Zeile)
        self.activity_reminded_at: float | None = None  # letzte Erinnerung activity_missing
        self.first_check = True               # Erinnerung an status/activity nach dem Join (Restore: aus)
        self.said_at: float | None = None      # letzter say über die Bridge
        self.activity_lines: deque[str] = deque(maxlen=ACTIVITY_RING)  # POST /api/bridge/activity
        self.activity_sent: list[str] | None = None   # zuletzt publizierte Zeilen
        # Kontext und Folgefragen je Zeile (entrymeta.py, CLI 0.21.4): {Zeile: {context?, faq?}}
        self.activity_meta: dict[str, dict] = {}
        self.activity_goals: dict[str, int] = {}   # Feed-Zeile -> Ziel-Nr (goals.py), parallel zu lines
        self.goal_nr: int | None = None            # Session-Ziel: das letzte `goal` eines status (Vererbung)
        self.activity_pub_at: float | None = None     # letzte Publikation (Rate-Limit)
        self.activity_task: asyncio.Task | None = None  # verzögerte Publikation (letzte gewinnt)
        self.activity_unsent = 0   # Zeilen seit der letzten Publikation (Ring-Überlauf, _publish_activity_soon)
        self.user_at: float | None = None      # letzter Nutzer-Turn
        self.agent_said = AgentSaid()          # Deltas eigene Sätze seit dem letzten `next`
        self.operators_said = OperatorsSaid()  # Sätze ANDERER Operatoren seit dem letzten `next`
        self.label = ""                        # eigenes Chip-Label (vh.name), für addressed_to_you
        # 0.24.1 Datenkanal-Weiche (join data_channel=true, CLI --data-channel): ein Nutzer-Turn
        # weckt diese Session nur, wenn er an sie gerichtet ist (Name/Erwähnung oder
        # routed_by_delta); breite Turns (an alle, passiver Folge-Kontext) bleiben Kontext
        # (QuietTurns -> since_last). Eigene decision/helper_decision wecken immer. Default aus.
        self.data_channel = False
        self.quiet = QuietTurns()
        self.op_wake_at: float | None = None   # letzte Weckung durch eine Anrede (type operator)
        self.alive_at: float | None = None     # letztes stellvertretendes operator.alive
        self.idle_sent: bool | None = None     # bridge_idle im letzten operator.alive
        self.seq_reserved = 0                  # say-seq bis hier in bridge_store reserviert
        self.persisted_at = 0.0                # letztes last_active in bridge_store
        self.notice: dict | None = None        # bridge_mode-Hinweis, einmal im ersten `next`
        self.human_state_last: dict | None = None  # zuletzt gemeldeter Zustand der Menschen (human_state)
        self.ready: asyncio.Event | None = None  # gesetzt, solange ein Restore verbindet
        self.card_seq = 0                      # show: laufende Nummer der Karten dieser Session
        self.emoji = ""                        # Chip-Emoji (chip.EMOJIS), "" = keins
        self.emoji_at: float | None = None     # Zeitpunkt der letzten Emoji-Änderung (epoch)
        self.early: dict[str, dict] = {}       # Board/Feed aus den ersten EARLY_REPEAT_S (einmal wiederholt)
        self.presence = {"left": False}        # Mensch weg (human_left gemeldet); wire_presence, join
        self.greet_on_return = ""              # Gruß beim Join ohne Menschen: Delta spricht ihn bei der Rückkehr
        self.relay_posts: dict[str, deque[float]] = {}  # Rate-Limit je Relay-Token (POST /api/activity/relay)
        self.claimed = False                   # Agent hat die Session abgeholt (erstes next/say/...)
        # Antworten auf Fragen von Helfer-Sessions (decide mit sender, Produktentscheidung 19.10.): je sender
        # eine Inbox im Speicher (endet mit dem Call), nie im eigenen `next` dieser Session
        self.relay_inbox: dict[str, deque[dict]] = {}
        self.relay_cond: asyncio.Condition | None = None
        self.relay_ids: set[str] | None = None  # None = Kennung aus dem Token-Hash (relay_sid)

    def relay_default_id(self) -> str:
        from .tokens import relay_sid  # noqa: PLC0415

        return relay_sid(self.token_hash)

    def relay_part(self) -> str:
        return f"relay:{self.token_hash}"

    def expires_in(self) -> int | None:
        """Sekunden bis zum Admin-Deckel; None = kein Deckel (Default)."""
        if self.expires_at is None:
            return None
        return max(0, int(self.expires_at - time.monotonic()))

    # ---- liveness ------------------------------------------------------- #
    def touch(self) -> None:
        self.last_active = time.monotonic()
        self.claimed = True
        if self.last_active - self.persisted_at >= bridge_store.TOUCH_EVERY_S:
            self.persisted_at = self.last_active
            bridge_store.touch(self.token_hash)

    def idle_for(self) -> float:
        return 0.0 if self.busy else max(0.0, time.monotonic() - self.last_active)

    def serving(self) -> bool:
        """Session lebt: SSE verbunden, `next` läuft oder say/next/send im Idle-Fenster."""
        if self.ended:
            return False
        window = self.idle_timeout_s if self.idle_timeout_s > 0 else DEFAULT_IDLE_MIN * 60
        return bool(self.busy or self.subs or self.idle_for() < window)

    def read_for(self, now: float | None = None) -> float:
        """Sekunden seit dem letzten Lesen (lesewache.py): 0, solange ein `next` offen ist, sonst seit dessen
        Ende (vor dem ersten `next`: seit dem Join). say/status/activity zählen hier NICHT."""
        if self.busy or self.subs:
            # offene SSE-Verbindung (/api/bridge/events, CLI im Bridge-Betrieb): Ereignisse kommen dort sofort an,
            # das zählt als Lesen (Blocker 1 Review #1127: read_s wuchs sonst ab dem Join ohne Ende).
            return 0.0
        t = time.monotonic() if now is None else now
        last = self.next_end_at if self.next_end_at is not None else self.created
        return max(0.0, t - last)

    def bridge_idle(self, now: float | None = None) -> bool:
        """Der Agent hinter der Bridge holt gerade nicht ab (Live-Fund 22.10., MCP aus einer
        Chat-App am Handy): kein `next` offen und seit BRIDGE_IDLE_S keins mehr. Eine MCP-Session
        in einer Chat-App lauscht nach ihrem Zug nicht weiter (next ist Long-Poll, nichts weckt
        sie). Signal für Delta (operator.alive bridge_idle), ohne Gate-Logik hier."""
        if self.busy or bridge_idle_s() <= 0:
            return False
        t = time.monotonic() if now is None else now
        last = self.next_end_at if self.next_end_at is not None else self.created
        return t - last >= bridge_idle_s()

    async def heartbeat(self, now: float) -> None:
        """operator.alive wie die CLI: {alive, ts, idle_s} alle ALIVE_EVERY_S, solange serving().
        Dazu listening (ein `next` ist offen) und bridge_idle; wechselt bridge_idle, geht das
        Lebenszeichen sofort raus statt erst im nächsten 10-s-Takt."""
        if ALIVE_EVERY_S <= 0:
            return
        idle = self.bridge_idle(now)
        if self.alive_at is not None and now - self.alive_at < ALIVE_EVERY_S and idle == self.idle_sent:
            return
        if not self.serving():
            return
        if not (self.claimed or self.busy):  # Join ohne Abnehmer (verwaister Long-Poll): kein Chip
            return
        self.alive_at = now
        self.idle_sent = idle
        if idle:
            logger.info("[bridge] idle room=%s identity=%s", self.room_name, self.identity)
        with contextlib.suppress(Exception):
            await self.publish("operator.alive", {"alive": True, "ts": round(time.time(), 3),
                                                  "idle_s": round(self.idle_for(), 1),
                                                  "read_s": round(self.read_for(now), 1),
                                                  "listening": bool(self.busy), "bridge_idle": idle})

    def wake_allowed(self) -> bool:
        now = time.monotonic()
        if self.op_wake_at is not None and now - self.op_wake_at < OPERATOR_WAKE_S:
            return False
        self.op_wake_at = now
        return True

    def wake_event(self, ev: dict) -> None:
        """Queue a woken event; in data-channel mode the buffered quiet turns ride along as
        `since_last` (the context stays), then the queue wakes a waiting `next`."""
        if self.data_channel:
            self.quiet.attach(ev)
        self.events.put_nowait(ev)

    def quiet_user_turn(self, ev: dict, scope: str = "") -> None:
        """Data-channel: a broad user turn that must NOT wake this session. It is kept as
        read-only context and delivered with the next woken event (since_last)."""
        self.quiet.add(ev, scope)

    def send_allowed(self) -> bool:
        now = time.monotonic()
        while self.sends and now - self.sends[0] > SEND_WINDOW_S:
            self.sends.popleft()
        if len(self.sends) >= SEND_LIMIT:
            return False
        self.sends.append(now)
        return True

    # ---- SSE fan-out ---------------------------------------------------- #
    def add_sub(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=SSE_QUEUE_MAX)
        self.subs.add(q)
        self.sse_seen = True
        self.sse_gone_at = None
        return q

    def remove_sub(self, q: asyncio.Queue) -> None:
        self.subs.discard(q)
        if not self.subs:
            self.sse_gone_at = time.monotonic()

    def broadcast(self, ev: dict) -> None:
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # slow client: drop the oldest, keep the newest
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(ev)

    def peers(self) -> list[dict]:
        out = [peer_info(p, self.speakers) for p in self.room.remote_participants.values()]
        return sorted(out, key=lambda d: d["identity"])

    def room_state(self) -> dict:
        return {"type": "room-state", "peers": self.peers(), "humans_present": self.humans_present()}

    def maybe_room_state(self) -> None:
        st = self.room_state()
        sig = (st["humans_present"],
               *((d["identity"], d["kind"], d["audio"], d["speaking"]) for d in st["peers"]))
        if sig != self._last_state:
            self._last_state = sig
            self.broadcast(st)

    # ---- publishing ----------------------------------------------------- #
    def tag_say(self, payload: dict) -> dict:
        """CLI envelope: {text, _seq, _ts, mode?...}."""
        if "_seq" in payload:
            return payload
        self.seq += 1
        if self.seq > self.seq_reserved:  # nach einem Neustart geht seq nur weiter nach oben
            self.seq_reserved = self.seq + bridge_store.SEQ_BLOCK
            bridge_store.reserve_seq(self.token_hash, self.seq_reserved)
        self.said_at = time.monotonic()
        env = {"text": payload.get("text", ""), "_seq": self.seq, "_ts": time.time()}
        env.update({k: v for k, v in payload.items() if k != "text"})
        return env

    def human_identities(self) -> list[str]:
        """Menschen im Raum (Ziel von delta.ui, nie Agenten oder der Worker)."""
        out = []
        with contextlib.suppress(Exception):
            for p in self.room.remote_participants.values():
                if humans.is_human(getattr(p, "identity", ""), getattr(p, "kind", None),
                                   dict(getattr(p, "attributes", None) or {})):
                    out.append(p.identity)
        return out

    def human_state(self) -> dict:
        """{mic_muted, speaker_muted, away} der Menschen im Raum (humanstate.state_of)."""
        from .humanstate import state_of  # noqa: PLC0415

        ids = set(self.human_identities())
        with contextlib.suppress(Exception):
            return state_of([p for p in self.room.remote_participants.values() if p.identity in ids],
                            getattr(self.room, "metadata", "") or "")
        return state_of([])

    def humans_present(self) -> int:
        """Menschen im Raum (ohne Agenten, Delta, Bots)."""
        return len(self.human_identities())

    async def publish_to(self, topic: str, payload: dict, identities: list[str]) -> None:
        """Zuverlässig nur an `identities` (z. B. delta.ui an die Menschen)."""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self.room.local_participant.publish_data(data, reliable=True, topic=topic,
                                                       destination_identities=identities)

    async def liveness_emit(self, ch: Any) -> None:
        """Helfer-Liveness: Warnung/Entwarnung an die Seite (operator.status, op helper_liveness;
        direkt, nicht über publish: kein Board, kein Frühwiederholen) und Ereignis in mein `next`."""
        data = json.dumps(ch.page(), ensure_ascii=False).encode("utf-8")
        await self.room.local_participant.publish_data(data, reliable=True, topic="operator.status")
        ev = ch.router()
        if ev is not None:
            self.events.put_nowait(ev)

    async def publish(self, topic: str, payload: dict, *, own: bool = True) -> None:
        """`own` False: Feed-Publikation der Bridge selbst (Ringpuffer); ob sie als
        Aktivität des Agenten zählt, haben add_activity bzw. add_joined_line schon gesetzt."""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self.room.local_participant.publish_data(data, reliable=True, topic=topic)
        if topic in EARLY_TOPICS and "sub" not in payload and EARLY_REPEAT_S > 0 and time.monotonic() - self.created < EARLY_REPEAT_S:
            # Board/Feed direkt nach dem Join (curl-Quickstart): der Browser kennt den neuen
            # Teilnehmer oft noch nicht und verwirft das Paket (E2E 10.10.). Einmal wiederholen,
            # sobald das Fenster vorbei ist; der neueste Stand gewinnt.
            first = topic not in self.early
            self.early[topic] = payload
            if first:
                self._spawn_early(topic)
        if topic == "operator.status" and "sub" in payload:
            pass   # Helfer-Board (sub): kein Lebenszeichen und nicht das Board dieses Agenten
        elif topic == "operator.status":
            self.status_at = time.monotonic()
            self.board_seen = True
            b = board_mod.normalize_board(payload)
            self.board_working = bool(b and (b["doing"] or b["open"]))
            self.board_doing = b["doing"] if b else None
        elif topic == "operator.activity":
            if own:
                self.activity_at = time.monotonic()
                self.activity_own = True
            lines = activity_mod.normalize_activity(payload)
            self.activity_last = lines[-1] if lines else None
            self.activity_last_at = time.monotonic()

    def _spawn_early(self, topic: str) -> None:
        async def _later() -> None:
            await _early_wait(max(0.0, EARLY_REPEAT_S - (time.monotonic() - self.created)))
            payload = self.early.get(topic)
            if payload is None or self.ended:
                return
            with contextlib.suppress(Exception):
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                await self.room.local_participant.publish_data(data, reliable=True, topic=topic)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_later())

    def board_now(self, now: float | None = None) -> dict | None:
        """{doing, age_s} des zuletzt publizierten Boards (was Delta weiß) oder None."""
        if self.board_doing is None:
            return None
        return {"doing": self.board_doing, "age_s": int(self.status_age(now))}

    def activity_now(self, now: float | None = None) -> dict | None:
        """{text, age_s} der neuesten zuletzt publizierten Feed-Zeile (ohne Uhrzeit) oder None."""
        if not self.activity_last or self.activity_last_at is None:
            return None
        now = time.monotonic() if now is None else now
        text = _CLOCK.sub("", self.activity_last).strip()
        return {"text": text, "age_s": int(max(0.0, now - self.activity_last_at))}

    def activity_allowed(self) -> bool:
        now = time.monotonic()
        while self.activity_posts and now - self.activity_posts[0] > SEND_WINDOW_S:
            self.activity_posts.popleft()
        if len(self.activity_posts) >= ACTIVITY_LIMIT:
            return False
        self.activity_posts.append(now)
        return True

    def status_age(self, now: float | None = None) -> float:
        """Sekunden seit dem letzten Board (noch nie gesetzt: seit Join)."""
        return max(0.0, (time.monotonic() if now is None else now) - self.status_at)

    def activity_age(self, now: float | None = None) -> float:
        """Sekunden seit dem letzten Aktivitäts-Update (noch nie gesetzt: seit Join)."""
        return max(0.0, (time.monotonic() if now is None else now) - self.activity_at)

    def status_stale(self, now: float | None = None) -> bool:
        """Board älter als STATUS_STALE_S und seither hat der Nutzer gesprochen."""
        now = time.monotonic() if now is None else now
        return (self.user_at is not None and self.user_at > self.status_at
                and self.status_age(now) > STATUS_STALE_S)

    def working(self, now: float, threshold: float) -> bool:
        """Agent arbeitet: Board mit doing/open, say in den letzten ACTIVE_SAY_S oder
        seit Join länger als `threshold` noch nie ein Board."""
        if self.board_working:
            return True
        if self.said_at is not None and now - self.said_at <= ACTIVE_SAY_S:
            return True
        return not self.board_seen and now - self.created > threshold

    def stale_error(self, now: float | None = None) -> dict | None:
        """{status_age_s, activity_age_s, message} solange der Agent arbeitet und Board oder
        Aktivitätslog älter als stale_error_s() sind; sonst None. Ein Alter ist null, wenn
        dieser Teil frisch ist. Dazu die Erinnerung activity_missing (activity_reminder)."""
        if self.ended:
            return None
        now = time.monotonic() if now is None else now
        threshold = stale_error_s()
        st_age = ac_age = None
        if threshold > 0 and self.working(now, threshold):
            st, ac = self.status_age(now), self.activity_age(now)
            st_age = int(st) if st > threshold else None
            ac_age = int(ac) if ac > threshold else None
        lang = " " + lang_line(room_lang(self.room))
        missing = self.first_missing(now)
        if missing:
            msg = first_missing_message(missing, self.surface)
            st_part = st_age if "status" not in missing else None
            ac_part = ac_age if "activity" not in missing else None
            if st_part is not None or ac_part is not None:
                msg += " " + stale_error_message(st_part, ac_part, self.surface)
            return {"status_age_s": int(self.status_age(now)) if "status" in missing else st_age,
                    "activity_age_s": int(self.activity_age(now)) if "activity" in missing else ac_age,
                    "status_missing": "status" in missing, "activity_missing": "activity" in missing,
                    "message": msg + lang}
        if st_age is None and ac_age is None:
            return None
        return {"status_age_s": st_age, "activity_age_s": ac_age,
                "message": stale_error_message(st_age, ac_age, self.surface) + lang}

    def first_missing(self, now: float) -> list[str]:
        """Pflichten nach dem Join noch offen (status nie gesetzt, keine eigene activity),
        Join länger als activity_remind_s() her und die letzte Erinnerung mindestens
        ACTIVITY_REMIND_EVERY_S alt: die fehlenden Punkte (und merken), sonst []."""
        wait = activity_remind_s()
        if wait <= 0 or not getattr(self, "first_check", True) or now - self.created < wait:
            return []
        missing = [k for k, done in (("status", self.board_seen), ("activity", self.activity_own)) if not done]
        if not missing:
            return []
        if self.activity_reminded_at is not None and now - self.activity_reminded_at < ACTIVITY_REMIND_EVERY_S:
            return []
        self.activity_reminded_at = now
        return missing

    async def add_joined_line(self) -> None:
        """Join: "<Label> joined" (DE "<Label> ist dazugekommen") als erste Feed-Zeile,
        damit das Aktivitäts-Panel sofort etwas zeigt. Zählt nicht als Aktivität."""
        label = (self.label or "").strip() or "Agent"
        line = activity_mod._clean(f"{time.strftime('%H:%M:%S')} {joined_line(label, room_lang(self.room))}")
        self.activity_lines.append(line)
        if JOINED_LINE_DELAY_S <= 0:
            await self._publish_joined()
            return
        self.activity_task = asyncio.get_running_loop().create_task(self._publish_joined(JOINED_LINE_DELAY_S))

    async def _publish_joined(self, wait: float = 0.0) -> None:
        """Join-Zeile (samt eigener Zeilen aus dem Fenster) publizieren; verbraucht kein
        Publikationsfenster. Nach leave nie (end() bricht ab, _publish_activity prüft ended)."""
        with contextlib.suppress(asyncio.CancelledError):
            if wait > 0:
                await asyncio.sleep(wait)
            await self._publish_activity()
            self.activity_pub_at = None

    def _note_meta(self, line: str, meta: dict | None, goal: int | None = None) -> None:
        if meta:
            self.activity_meta[line] = dict(meta)
        if goal:
            self.activity_goals[line] = goal
        keep = set(self.activity_lines)
        for k in [k for k in self.activity_meta if k not in keep]:
            self.activity_meta.pop(k, None)
        for k in [k for k in self.activity_goals if k not in keep]:
            self.activity_goals.pop(k, None)

    async def add_activity(self, text: str, meta: dict | None = None, goal: int | None = None) -> str | None:
        """POST /api/bridge/activity: `HH:MM:SS note: <text>` an den Ringpuffer hängen
        (gescrubbt, gekappt wie activity.py) und operator.activity publizieren, höchstens
        alle ACTIVITY_PUBLISH_S, nur bei Änderung, die letzte gewinnt. Gibt die Zeile
        zurück oder None bei leerem Text."""
        desc = cut_words(activity_mod._clean(text), NOTE_MAX)   # CLI-Parität (DESC_MAX), an Wortgrenze
        if not desc:
            return None
        line = activity_mod._clean(f"{time.strftime('%H:%M:%S')} note: {desc}")
        self.activity_lines.append(line)
        self._note_meta(line, meta, goal)
        self.activity_at = time.monotonic()
        self.activity_own = True
        await self._publish_activity_soon()
        return line

    async def add_relay_activity(self, label: str, text: str, meta: dict | None = None,
                                 goal: int | None = None) -> str | None:
        """POST /api/activity/relay: Zeile `HH:MM:SS relay: Helfer <Label>: <text>` in den Feed
        dieser Session (gleiches Scrubbing, gleiche Länge, gleicher Publikationstakt wie
        add_activity). Zählt NICHT als eigene Aktivität des Agenten (activity_at/_own
        bleiben), wird nie direkt gesprochen, nur über Deltas normales Vorlesen des Feeds."""
        desc = cut_words(activity_mod._clean(text), NOTE_MAX)   # CLI-Parität (DESC_MAX), an Wortgrenze
        if not desc:
            return None
        body = relay_line(label, desc, room_lang(self.room))
        line = activity_mod._clean(f"{time.strftime('%H:%M:%S')} relay: {body}")
        self.activity_lines.append(line)
        self._note_meta(line, meta, goal)
        await self._publish_activity_soon()
        return line

    async def _publish_activity_soon(self) -> None:
        # Viele Helfer (Produktentscheidung 19.10.): der Ring hält ACTIVITY_RING Zeilen. Kämen in einem
        # Fenster mehr neue Zeilen, als er hält, fielen die ältesten ungesendet heraus und kämen
        # nie auf der Seite oder bei Delta an. Kurz davor sofort publizieren, auch mitten im Fenster.
        self.activity_unsent += 1
        if self.activity_unsent >= ACTIVITY_RING - 1:
            await self._publish_activity()
            return
        if self.activity_task is not None and not self.activity_task.done():
            return  # läuft schon: nimmt beim Fensterende den neuesten Stand mit
        now = time.monotonic()
        wait = 0.0 if self.activity_pub_at is None else ACTIVITY_PUBLISH_S - (now - self.activity_pub_at)
        if wait <= 0:
            await self._publish_activity()
            return
        self.activity_task = asyncio.get_running_loop().create_task(self._publish_activity_later(wait))

    async def _publish_activity_later(self, wait: float) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(wait)
            await self._publish_activity()

    async def _publish_activity(self) -> None:
        if self.ended:
            return
        lines = list(self.activity_lines)
        if lines == self.activity_sent:
            return
        self.activity_sent = lines
        self.activity_unsent = 0
        self.activity_pub_at = time.monotonic()
        payload: dict = {"lines": lines, "ts": round(time.time(), 3), "op": self.identity}
        meta = [self.activity_meta.get(ln) or {} for ln in lines]
        if any(meta):  # wie die CLI 0.21.4: parallel zu lines, nur für Delta
            payload["meta"] = meta
        goals_ = [self.activity_goals.get(ln) or 0 for ln in lines]
        if any(goals_):   # Ziel je Zeile (goals.py), parallel zu lines, 0 = ohne Ziel; die Seite gruppiert danach
            payload["goals"] = goals_
        with contextlib.suppress(Exception):
            await self.publish("operator.activity", payload, own=False)

    async def decide(self, req: dict) -> dict:
        """Decision Board: Anfrage per LiveKit-RPC an Delta (Worker, decisions.RPC_METHOD);
        der Worker hält den Stand und prüft, dass nur der Anleger ändert. -> Antwort-Dict
        {ok, id, number} oder {ok: false, status, detail}."""
        from . import decisions  # noqa: PLC0415

        return await self._worker_rpc(decisions.RPC_METHOD, req)

    async def delta_notes(self, req: dict) -> dict:
        """Gesprächsregeln/Fakten für Delta per LiveKit-RPC an den Worker (deltanotes.RPC_METHOD)."""
        from . import deltanotes  # noqa: PLC0415

        return await self._worker_rpc(deltanotes.RPC_METHOD, req)

    async def open_decisions(self) -> dict:
        """Offene Entscheidungen des Calls (auch der Helfer) per RPC an den Worker
        (decisions.RPC_LIST). -> {ok, open, count} oder {ok: false, status, detail}."""
        from . import decisions  # noqa: PLC0415

        return await self._worker_rpc(decisions.RPC_LIST, {})

    async def _worker_rpc(self, method: str, req: dict) -> dict:
        worker = next((p.identity for p in self.room.remote_participants.values()
                       if _kind_int(p) == 4), None)
        if worker is None:
            return {"ok": False, "status": 503, "detail": "voicebot not in the call, try again shortly"}
        deadline = time.monotonic() + DECIDE_READY_S
        while True:
            raw = await self.room.local_participant.perform_rpc(
                destination_identity=worker, method=method,
                payload=json.dumps(req, ensure_ascii=False), response_timeout=DECIDE_TIMEOUT_S)
            out = json.loads(raw or "{}")
            if not isinstance(out, dict):
                return {"ok": False, "status": 502, "detail": "bad answer"}
            # 425: Delta kennt uns noch nicht (decide direkt nach join, ohne Wirkung): neu fragen
            if out.get("status") != 425 or time.monotonic() >= deadline:
                return out if out.get("status") != 425 else {
                    "ok": False, "status": 503, "detail": "voicebot not ready, try again shortly"}
            await asyncio.sleep(0.25)

    async def say(self, text: str, mode: str | None = None, *, priority: str | None = None,
                  emotion: object = None, shape: object = None, ref: dict | None = None) -> int:
        extra = {"mode": mode} if mode else {}
        if ref:  # Bezug auf Karte/Entscheidung (sayref.py): der Worker prüft, ob es sie gibt
            extra["ref"] = ref
        if priority:
            extra["priority"] = priority
        if emotion is not None:  # vh.visual: der Worker prüft und reicht durch
            extra["emotion"] = emotion
        if shape is not None:
            extra["shape"] = shape
        env = self.tag_say({"text": text, **extra})
        await self.publish("operator.say", env)
        return int(env["_seq"])

    # ---- end ------------------------------------------------------------ #
    async def end(self, reason: str, *, disconnect: bool = True) -> None:
        if self.ended:
            return
        self.ended = True
        self.ended_at = time.monotonic()
        self.end_reason = reason
        self.end_detail, self.end_message = self._explain_end(reason)
        logger.info("[bridge] end room=%s identity=%s reason=%s detail=%s", self.room_name,
                    self.identity, reason, self.end_detail)
        final = self.ended_event()
        await self.events.close(final)
        if self.relay_cond is not None:   # wartende relay/next sofort beenden
            await self._relay_notify()
        self.broadcast(final)
        if disconnect:
            if reason in LEAVE_REASONS:   # Board-Hygiene: Board und Karten dieses Agenten abräumen (Worker)
                with contextlib.suppress(Exception):
                    await self.room.local_participant.publish_data(b"{}", reliable=True, topic="operator.leave")
            if self.alive_at is not None:  # wie die CLI beim Verlassen: Chip sofort weg
                with contextlib.suppress(Exception):
                    await self.publish("operator.alive", {"alive": False, "ts": round(time.time(), 3)})
            with contextlib.suppress(Exception):
                await self.room.disconnect()
        if not (DRAINING and not disconnect):  # Neustart: Session bleibt für den neuen Prozess
            bridge_store.mark_ended(self.token_hash, reason)
            self.relay_drop_state()
        with contextlib.suppress(Exception):  # Call-Ende: hochgeladene Dateien des Raums weg
            datachannel.on_session_end(self, reason)
        if self.guard_task is not None and self.guard_task is not asyncio.current_task():
            self.guard_task.cancel()
        if self.activity_task is not None and self.activity_task is not asyncio.current_task():
            self.activity_task.cancel()


    def _explain_end(self, reason: str) -> tuple[str | None, str | None]:
        """Raum vom Server beendet: Grund aus call_end (Worker) oder ended_rooms (Janitor)
        holen, damit der Agent nicht nur "call has ended" sieht (Vorfall 07.10.)."""
        if reason == "replaced":
            return None, REPLACED_MSG
        if reason not in ("ROOM_DELETED", "ROOM_CLOSED") and self.call_end is None:
            return None, None
        ce = self.call_end or {}
        detail = str(ce.get("reason") or "") or None
        if detail is None:
            try:
                from . import freetier  # noqa: PLC0415
                detail = freetier.room_ended(self.room_name)
            except Exception:  # noqa: BLE001
                detail = None
        grace = ce.get("grace_s")
        if grace is None and detail in ("no_human", "idle_no_human"):
            # Janitor-Weg: wir waren als Agent im Raum -> die Agenten-Frist galt
            grace = humans.agent_no_human_seconds()
        return detail, humans.ended_message(detail, grace if isinstance(grace, (int, float)) else None)

    def ended_event(self) -> dict:
        ev: dict = {"type": "ended", "reason": self.end_reason}
        if self.end_detail:
            ev["detail"] = self.end_detail
        if self.end_message:
            ev["message"] = self.end_message
        return ev


OPERATOR_WAKE_S = 5.0  # höchstens eine Weckung (type operator) je Empfänger in diesem Fenster


def address_fields(session: Session, text: str, *, operator_line: bool = False,
                   payload: dict | None = None) -> dict:
    """addressed_to (Labels/Namen inkl. "Delta"), addressed_to_you; Nutzer-Auftrag an Delta
    allein: addressed_to_you + routed_by_delta (Delta prüft, der Agent erledigt); bei Operator-Zeilen
    zusätzlich to_human (keine Anrede = an den Menschen; oder ein Mensch angesprochen).
    Deterministisch (addressing.py), nichts wird geloggt."""
    from .addressing import DELTA, addressed, names_of, roster  # noqa: PLC0415
    from .delta_turn import routed_to_agent  # noqa: PLC0415

    me = session.label or session.identity
    ids = (payload or {}).get("addressed_ids")
    if not operator_line and isinstance(ids, list):
        # Worker hat den Adressaten für ALLE Agenten bestimmt (addressing.resolve, Inhaber
        # 20.10.): Name/STT-Variante, Erwähnung, Folge-Kontext, sonst "all"
        mine = session.identity in ids
        out = {"addressed_to": [str(x) for x in (payload.get("addressed_to") or [])],
               "addressed_to_you": mine, "addressed_by": str(payload.get("addressed_by") or "")}
        wake = payload.get("wake")
        if isinstance(wake, dict):
            # Gezieltes Wecken (addressing.wake_fields): wake_you = diese Session ist gemeint
            out["wake"] = wake
            out["wake_you"] = session.identity in (wake.get("ids") or [])
        if mine and payload.get("routed_by_delta"):
            out["routed_by_delta"] = True
        return out
    r = roster(session.room.remote_participants.values(), extra={session.identity: me})
    a = addressed(text, names_of(r))
    out = {"addressed_to": a["to"], "addressed_to_you": me in a["to"]}
    if operator_line:
        out["to_human"] = not a["to"] or any(h in a["to"] for h in r["humans"])
    elif a["to"] == [DELTA] and routed_to_agent(text):
        # Nutzer gibt Delta einen Auftrag: Delta lehnt nie ab, sagt "Ich prüfe das gerade."
        # und der Auftrag gehört dem Agenten (Produktentscheidung 19.10.2026, delta_turn.routed_to_agent).
        out["addressed_to_you"] = True
        out["routed_by_delta"] = True
    return out


def wire(session: Session) -> None:
    """Hook the room's events into SSE + the `next` queue (what the CLI listens to)."""
    room = session.room

    def _on_data(pkt: Any) -> None:
        topic = (getattr(pkt, "topic", "") or "").strip()
        try:
            payload = json.loads(bytes(pkt.data).decode("utf-8"))
        except Exception:  # noqa: BLE001  CLI drops non-JSON packets too
            return
        part = getattr(pkt, "participant", None)
        sender = getattr(part, "identity", None) if part is not None else None
        # LiveKit-Art des Absenders (vom Server vergeben, 4 = Agent/Worker): die CLI nimmt Antworten auf
        # Entscheidungen nur vom Worker an (voicehook-agent 0.36.1); ohne Absender kein Feld.
        skind = {"sender_kind": _kind_int(part)} if part is not None else {}
        if topic == cards_mod.ACK_TOPIC:
            # Bild einer Karte geladen? (cards.AckWaiter) Nur intern, nie im SSE-Strom.
            cards_mod.ACKS.note(payload, sender)
            return
        if topic == "operator.ledger":
            # Buchhaltung (ledger.py): nur vom Worker, sonst verworfen; letzter Stand für /api/bridge/ledger
            if (_kind_int(part) == WORKER_KIND and isinstance(payload, dict) and payload.get("v") == 1
                    and payload.get("agent") in (None, session.identity)):   # F6: nur der eigene Stand
                session.ledger = payload
            else:
                logger.info("[bridge] ledger nicht vom worker verworfen kind=%d", _kind_int(part))
            return
        if topic == datachannel.TOPIC:
            # Datenkanal (datachannel.py): nur von Operatoren dieses Raums an mich, sonst
            # verworfen (auch nicht im SSE-Strom); nie geloggt, weckt nie den Worker.
            ev = datachannel.receive_event(session, sender, payload)
            if ev is not None:
                session.broadcast({"type": "data", "topic": topic, "payload": ev, "sender": sender, **skind})
                session.events.put_nowait(ev)
            return
        session.broadcast({"type": "data", "topic": topic, "payload": payload, "sender": sender, **skind})
        if not isinstance(payload, dict):
            return
        if topic == "transcript":
            if payload.get("role") == "user" and not _from_worker(part, sender):
                # Nutzer-Transkripte (mit speaker_owner/routed_by_delta) setzt NUR der Worker (Review #928):
                # ein Gast-Paket mit speaker_owner=true hätte sonst als Besitzer gegolten. Verworfen, gezählt
                # wie die anderen Worker-Topics (#959, foreign_drops).
                drops = getattr(session, "foreign_drops", None)
                if drops is None:   # Testattrappen ohne __init__
                    session.foreign_drops = drops = {}
                drops["transcript"] = drops.get("transcript", 0) + 1
                logger.info("[bridge] transcript verworfen (kein Worker) n=%d", drops["transcript"])
                return
            if payload.get("role") == "agent" and _is_final(payload):
                session.agent_said.add(payload.get("text", ""))
            op = str(payload.get("op") or "")
            if payload.get("role") == "operator" and _is_final(payload) and op and op != session.identity:
                peer = session.room.remote_participants.get(op)
                model = dict(getattr(peer, "attributes", None) or {}).get("vh.model", "")
                addr = address_fields(session, payload.get("text", ""), operator_line=True)
                if addr["addressed_to_you"] and session.wake_allowed():
                    # 3A: eine an mich gerichtete Operator-Zeile weckt `next` (type operator)
                    session.events.put_nowait({
                        "type": "operator", "role": "operator", "op": op,
                        "speaker": str(payload.get("speaker") or "") or op,
                        **({"model": model} if model else {}),
                        "text": " ".join(str(payload.get("text") or "").split())[:OPERATORS_SAID_CHARS],
                        **addr, "ts": time.time()})
                else:
                    session.operators_said.add(payload.get("text", ""), op,
                                               str(payload.get("speaker") or ""), str(model or ""),
                                               extra=addr)
            ev = user_turn_event(payload)
            if ev is not None:
                ev.update(address_fields(session, ev["text"], payload=payload))
                if payload.get("to_kind") in ("helper", "helper_ambiguous"):
                    # An einen Helfer adressiert (Produktentscheidung 21.10.): Satz in dessen Inbox (falls
                    # er über MEIN Relay läuft), ich bekomme die Info-Kopie
                    ev.update(helper_info_fields(payload))
                    if session.relay_user_turn(payload) is not None:
                        logger.info("[address] helper inbox room=%s", session.room_name)
                session.user_at = time.monotonic()
                if session.data_channel and not addressing.wakes_data_channel(payload, session.identity):
                    # 0.24.1 Datenkanal: breiter Turn (an alle / passiver Folge-Kontext / nicht an
                    # mich) weckt nicht; er bleibt Kontext (since_last) ohne _notify()/wake.
                    scope = ""
                    w = payload.get("wake")
                    if isinstance(w, dict) and w.get("scope"):
                        scope = str(w["scope"])
                    session.quiet_user_turn(ev, scope)
                else:
                    session.wake_event(ev)
        elif topic in WORKER_ONLY_TOPICS and not _from_worker(part, sender):
            # Nur der Worker (LiveKit kind 4) schickt sie, wie operator.question_check. Ein Gast (kind 0)
            # könnte sonst answered_owner_signed/role/by fälschen: verwerfen, ohne Inhalt zählen
            session.foreign_drops[topic] = session.foreign_drops.get(topic, 0) + 1
            logger.info("[bridge] %s verworfen (kein Worker) n=%d", topic, session.foreign_drops[topic])
        elif topic == "operator.revise":
            session.events.put_nowait(revise_event(payload))
        elif topic == "call_end":
            session.call_end = payload  # kommt vor dem Raum-Löschen: Grund + Frist merken
        elif topic == "operator.decision" and payload.get("type") == "decision":
            # Decision Board: der Worker schickt es nur an den Anleger (decisions.py). Frage
            # einer Helfer-Session (sender): in deren Inbox, nie ins eigene `next`
            ev = decision_event(payload)
            snd = payload.get("sender")
            if isinstance(snd, str) and snd:
                session.relay_inbox_put(snd, ev)
                # Kopie an den Haupt-Agenten (Produktentscheidung 19.10.): er weckt die oft untätige
                # Helfer-Session; Routing-Hinweis, nie selbst per Stimme beantworten
                hd = session.helper_decision_event(snd, ev)
                session.broadcast({"type": "data", "topic": HELPER_DECISION_TOPIC, "payload": hd,
                                   "sender": sender, **skind})
                session.wake_event(hd)   # own helper_decision: wakes (DC too); carries since_last
            else:
                session.wake_event(ev)   # own decision: wakes (DC too); carries since_last
        elif (topic == "operator.question_check" and payload.get("type") == "question_check"
                and _from_worker(part, sender)):
            # Sicherheitsnetz (question_check.py): nur vom Worker an mich. Meldung einer
            # Helfer-Session (sender): in deren Inbox, sonst ins eigene `next`
            ev = question_check_event(payload)
            snd = payload.get("sender")
            if isinstance(snd, str) and snd:
                session.relay_inbox_put(snd, ev)
            else:
                session.events.put_nowait(ev)
        elif topic == "operator.status_request":
            session.events.put_nowait({"type": "status_request", "role": "system",
                                       "text": str(payload.get("text", ""))[:200], "ts": time.time()})

    def _from_worker(part: Any, sender: str | None) -> bool:
        return 4 in (_kind_int(part), _kind_int(room.remote_participants.get(sender or "")))

    def _peer(kind: str) -> Callable[[Any], None]:
        def _h(p: Any) -> None:
            if kind == "peer-left":
                session.speakers.discard(p.identity)
            session.broadcast({"type": kind, **peer_info(p, session.speakers)})
            session.maybe_room_state()
        return _h

    def _on_attrs(changed: Any, p: Any) -> None:
        session.broadcast({"type": "peer-updated", **peer_info(p, session.speakers)})
        # Mikro/Ton aus, weg (humanstate.py): Wechsel als eigenes Ereignis in `next`
        st = session.human_state()
        if st != session.human_state_last:
            session.human_state_last = st
            session.events.put_nowait({"type": "human_state", "role": "system", **st, "ts": time.time()})

    def _on_speakers(spk: Any) -> None:
        session.speakers = {s.identity for s in spk}
        session.broadcast({"type": "speakers", "speakers": sorted(session.speakers)})
        session.maybe_room_state()

    def _track(state: str, pub_first: bool) -> Callable[..., None]:
        def _h(a: Any, b: Any, *_: Any) -> None:
            pub, p = (a, b) if pub_first else (b, a)
            if int(getattr(pub, "kind", 0)) != 1:
                return
            session.broadcast({"type": "track", "identity": p.identity, "state": state})
            session.maybe_room_state()
        return _h

    def _on_disconnected(*args: Any) -> None:
        reason = args[0] if args else None
        try:
            from livekit import rtc  # noqa: PLC0415
            name = rtc.DisconnectReason.Name(int(reason)) if reason is not None else "UNKNOWN"
        except Exception:  # noqa: BLE001
            name = str(reason) if reason is not None else "UNKNOWN"
        asyncio.get_running_loop().create_task(session.end(name, disconnect=False))

    room.on("data_received", _on_data)
    room.on("participant_connected", _peer("peer-joined"))
    room.on("participant_disconnected", _peer("peer-left"))
    room.on("participant_attributes_changed", _on_attrs)
    room.on("active_speakers_changed", _on_speakers)
    room.on("track_published", _track("on", True))
    room.on("track_unpublished", _track("off", True))
    room.on("track_muted", _track("mute", False))
    room.on("track_unmuted", _track("unmute", False))
    room.on("reconnecting", lambda *_: session.broadcast({"type": "reconnecting"}))
    room.on("reconnected", lambda *_: session.broadcast({"type": "reconnected"}))
    room.on("disconnected", _on_disconnected)


async def guard(session: Session, idle_say: str | None = DEFAULT_IDLE_SAY) -> None:
    """Optional max duration (admin cap, default off), idle guard (no say/next), SSE-gone guard."""
    try:
        while not session.ended:
            await asyncio.sleep(GUARD_TICK_S)
            now = time.monotonic()
            if session.expires_at is not None and now >= session.expires_at:
                await session.end("max_duration")
                return
            if session.idle_timeout_s > 0 and session.idle_for() >= session.idle_timeout_s:
                if idle_say:
                    if idle_say == DEFAULT_IDLE_SAY and room_lang(session.room) == "en":
                        idle_say = DEFAULT_IDLE_SAY_EN  # Englischer Raum: Abschied englisch
                    with contextlib.suppress(Exception):
                        await session.say(idle_say, "append")
                        await asyncio.sleep(min(1.0, GUARD_TICK_S * 5))
                await session.end("idle_timeout")
                return
            if (session.sse_seen and not session.subs and session.sse_gone_at is not None
                    and now - session.sse_gone_at >= SSE_GRACE_S):
                await session.end("sse_gone")
                return
            session.maybe_room_state()
            datachannel.FILES.purge()  # abgelaufene Dateien auch ohne Upload/Download freigeben
            await session.heartbeat(now)
    except asyncio.CancelledError:
        pass


class Registry:
    """In-process session store (the API runs as one uvicorn process)."""

    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.pending: list[tuple[str, str]] = []  # (room, ip) reserved during connect
        self.joins: dict[str, deque[float]] = {}

    def purge(self) -> None:
        now = time.monotonic()
        for h, s in list(self.sessions.items()):
            if s.ended and s.ended_at is not None and now - s.ended_at > ENDED_KEEP_S:
                self.sessions.pop(h, None)

    def active(self) -> list[Session]:
        return [s for s in self.sessions.values() if not s.ended]

    def _hit(self, key: str, limit: int) -> bool:
        """Gleitendes Fenster JOIN_WINDOW_S: True und zählen, solange unter `limit`."""
        now = time.monotonic()
        dq = self.joins.setdefault(key, deque())
        while dq and now - dq[0] > JOIN_WINDOW_S:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        if len(self.joins) > 5000:
            self.joins = {k: v for k, v in self.joins.items() if v}
        return True

    def join_allowed(self, ip: str) -> bool:
        """IP-Limit vor der Einladungsprüfung (bremst Raten); bekannte Egress-Netze frei."""
        return egress_trusted(ip) or self._hit(f"ip:{ip}", JOIN_LIMIT)

    def room_join_error(self, room: str) -> str | None:
        """Nach gültiger Einladung: Limit je Raum (= je Einladung) und global."""
        if not self._hit(f"room:{room}", JOIN_LIMIT_ROOM):
            return "too many joins for this room, try again later"
        if not self._hit("total", JOIN_LIMIT_TOTAL):
            return "too many joins, try again later"
        return None

    def capacity_error(self, room: str, ip: str) -> str | None:
        self.purge()
        act = [(s.room_name, s.ip) for s in self.active()] + self.pending
        if len(act) >= MAX_SESSIONS_TOTAL:
            return "bridge is full, try again later"
        if sum(1 for r, _ in act if r == room) >= MAX_SESSIONS_PER_ROOM:
            return "too many bridge sessions in this room"
        if not egress_trusted(ip) and sum(1 for _, i in act if i == ip) >= MAX_SESSIONS_PER_IP:
            return "too many bridge sessions from this address"
        return None

    def same_agent(self, room: str, label: str, identity: str | None,
                   exclude: Session | None = None) -> list[Session]:
        """Aktive Sessions desselben Agenten im Raum: gleiches Label (exakt, wie der Chip) oder
        gleiche explizite identity. Ohne Label und identity: keine (nicht unterscheidbar)."""
        key = (label or "").strip()
        return [s for s in self.active()
                if s is not exclude and s.room_name == room
                and ((key and (s.label or "").strip() == key)
                     or (identity and s.identity == identity))]

    def new_token(self) -> tuple[str, str]:
        tok = secrets.token_urlsafe(32)
        return tok, hash_token(tok)

    def add(self, s: Session) -> None:
        self.sessions[s.token_hash] = s

    def get(self, token: str) -> Session | None:
        if not token:
            return None
        self.purge()
        return self.sessions.get(hash_token(token))


REGISTRY = Registry()


def begin_drain() -> None:
    """SIGTERM an voicehook-http (Deploy/Neustart): Sessions nicht als beendet speichern
    und jeden wartenden `next` sofort mit timeout+reconnect beantworten, damit kein
    Long-Poll im Shutdown hängt (uvicorn wartet sonst bis zu 5 s und bricht ab)."""
    global DRAINING
    DRAINING = True
    for s in REGISTRY.active():
        for _ in range(s.busy):
            ev = {"type": "timeout", "reconnect": True, "ts": time.time()}
            with contextlib.suppress(RuntimeError):  # Loop schon zu: nichts mehr zu wecken
                s.loop.call_soon_threadsafe(s.events.put_nowait, ev)


def default_room_factory() -> Any:
    from livekit import rtc  # noqa: PLC0415  heavy import only when used

    return rtc.Room()


def default_room_options() -> Any:
    from livekit import rtc  # noqa: PLC0415

    # No audio needed: never subscribe (no RTP to the box process).
    return rtc.RoomOptions(auto_subscribe=False)


ROOM_FACTORY: Callable[[], Any] = default_room_factory
ROOM_OPTIONS: Callable[[], Any] = default_room_options
