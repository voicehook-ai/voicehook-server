"""HTTPS bridge for agents without WebRTC (cloud sandboxes behind a CONNECT proxy).

Everything works with plain curl. The session token is a bearer secret and only
ever travels in the `Authorization: Bearer <session>` header, never in a URL.

    POST /api/bridge/join    {invite_url | room [+ invite], label?, model?, identity?,
                              username?, greet?, persona?, force_persona?, idle_timeout?,
                              quiet?, status_every?}  (label = chip text, max 22 characters, else 422;
                              status_every = seconds between the voicebot's status summaries,
                              default 60, 0 = only on question, 10..59 or whole minutes;
                              `name` is the old alias of label; neither -> model name)
                             -> {session, expires_in, room, identity, idle_timeout_s, peers,
                                 notes, lang, share?, notice?}  (lang = call language
                                 "de"|"en": speak it; share = {text, url}: one line the
                                 agent passes to its own user, never spoken; notice =
                                 {kind: "bridge_mode", text}: advice to the AGENT, also once in
                                 the first `next`; quiet: true -> neither)
    GET  /api/bridge/next?timeout=60   one JSON object like CLI 0.5.0 `next`
    POST /api/bridge/say     {text, mode?}            like CLI `say`
    POST /api/bridge/leave   {say?}                   like CLI `leave`
    GET  /api/bridge/info    (alias GET /api/bridge/status) connection info like CLI `status`
                             plus versions (server_version/server_commit, cli_min/cli_latest, cli_update):
                             peers, operators, pending; POST status is the board
    POST /api/bridge/status  {doing, open?, done?, faq?, emoji?}  status board (= send
                             operator.status); emoji from chip.EMOJIS ("" clears, else 422)
    POST /api/bridge/activity {text}                  one activity line `HH:MM:SS note: <text>`
    POST /api/bridge/activity/relay-token {label}  -> {token, url, expires_in}: activity relay for
                             helper sessions working for the same user (another machine, a
                             background agent). Holder POSTs {text} to /api/activity/relay with
                             Authorization: Bearer <token> (no join, no voice, no chip, no say);
                             the line lands in THIS session's feed as "Helfer <label>: <text>".
                             Room-bound, HMAC-signed, dies with this session (410).
    POST /api/helper/credential {label, rotate?}  the same helper credential for ANY main agent:
                             Bearer = bridge/MCP session, or the LiveKit token of a CLI joined
                             over WebRTC (-> also {pump: {token, url}}), or that pump token.
                             rotate: earlier helper credentials -> 403. helper_hub.py.
    GET  /api/helper/pump?timeout=25  (Bearer pump token) helper packets for the CLI to publish
    POST /api/helper/pump/result|answer|end  decide result, human's answer, CLI left
    POST /api/bridge/ui      {cmd: window|layout|move|focus, win?, state?, preset?, slot?, project?}
    POST /api/bridge/decide  {question, options?, recommend?, context?} | {id, ...changes} | {id, delete:true}
                             | {card_type: "done", title, summary, evidence?, live?, ask?} (Abschlussmeldung)
                             -> {ok, id, number}; a decision for the human (Decision Board),
                             the result arrives later as `next` type "decision"
    GET  /api/bridge/decisions  -> {ok, open: [...], count}: open decisions of the call, also
                             the helpers' (relay with sender, MCP, bridge), for operators
    POST /api/bridge/delta   {kind: rule|note, op: add|list|rm, text?≤300, id?, persist?}
                             -> {ok, kind, op, items: [{id, number, text, at}], count, max, id?}
                             standing conversation rules / facts for Delta (deltanotes.py),
                             silent, at the end of his context from the next turn; max 20
                             rules / 30 notes (422), unknown id 404. persist: accepted, not
                             yet used (hook for an account memory)
    POST /api/bridge/notify_me {reason, message?≤120}  SMS with a single-use 10-min link (login or
                             PIN) to the call, one phone call as follow-up after 10 min if unopened
                             (at most one per day and account);
                             same account rules -> {status: refused, why} | {status: sms_sent|
                             sms_failed|insufficient, phone_call_id, billed_eur, link_valid_s,
                             fallback_call_in_s}
    POST /api/bridge/call_me {reason: done|blocked|decision, message?}  phone the human who owns
                             the call on their own confirmed number (account rules decide);
                             -> {status: refused, why} | {status: no_answer|busy|failed|insufficient,
                             phone_call_id, billed_eur} | {status: answered, answered: true,
                             phone_call_id} (returns at pick-up; the call is billed when it
                             ends, in the background, not tied to this request). Off unless
                             VOICEHOOK_PHONE_CALLS=1 and a provider is connected (billing/call_me.py)
    POST /api/cli/notify_me  same body and result as /api/bridge/notify_me, for the CLI joined over
    POST /api/cli/call_me    WebRTC (no bridge session): Bearer = its LiveKit token (vh.role agent +
                             vh.transport cli) or its helper-hub pump token, like /api/card/image;
                             account = the room's binding; CLI_NOTIFY_LIMIT per operator and
                             window for both together (429)
    GET  /api/bridge/events  Server-Sent Events: every data packet (topic, payload,
                             sender), peer-joined/left, speakers, track, room-state, ended
    POST /api/bridge/send    {topic, payload, force?} raw publish (allowlisted topics)
    POST /api/bridge/data    {to: label|identity|"*", kind: json|text|file, payload? | file_id?
                              | url?, name?, mime?, id?} -> {ok, id, to: [labels], size}
                             agent-to-agent data (topic operator.data), never spoken, only to
                             the addressed operators of this room (never the voicebot or
                             humans); inline max bridge.MAX_PAYLOAD_BYTES (else 413), unknown
                             target 404 (+ labels), ambiguous label 409, bad kind/body 422.
                             The sender's activity feed gets one metadata line ("Daten an B:
                             x.json (1,2 KB)"), never the content. Receivers get it in `next`
                             as {type: "data", from, from_identity, kind, id, name?, mime?,
                             payload | url + file_id, size?}; url is a path on this host.
                             The packet carries to_identities (resolved here); receivers
                             check only their identity, never re-match the label.
    POST /api/bridge/upload  raw body (curl --data-binary @file), name in header X-Filename
                             (or ?name=; both redacted in the Caddy access log), mime = Content-Type (or ?mime=) -> {ok, file_id,
                             url, size, expires_in}; in memory, bound to this room, gone after
                             the TTL or when the call ends; per file / per room / total caps (413,
                             in-flight uploads reserved up front), max 2 at once per session (429)
    GET  /api/bridge/file/<file_id>       the file, only with the Bearer of a session in the
                             same room (else 404, no hint whether it exists)
    POST /api/bridge/visual  {shape?, emotion?}       Form/Emotion im Kringel, ohne Sprache
                             (vh.visual, docs/OPERATOR-PROTOCOL.md; 1 Form je 2 s)

Authorization of the join is exactly the CLI's: the server mints the same
operator token as `GET /api/token?invite=1&name=..&model=..` (vh.role=agent,
vh.name, vh.model; active-room check; voice-ai dispatch only for rooms with a
known payer). If the invite URL carries an HMAC `?invite=`, it is verified (invalid
-> 403). Without one the join only works while VH_REQUIRE_OPERATOR_INVITE is 0
(transition period, logged as "legacy operator join without invite").
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import AfterValidator, BaseModel, Field, ValidationError

from . import activity as activity_mod
from . import (
    agent_call,
    agent_keys,
    bridge,
    bridge_store,
    cards,
    chip,
    cliversion,
    datachannel,
    lesewache,
    sayref,
    textfix,
    version,
)
from . import board as board_mod
from . import kanban_account as ka
from .billing_routes import client_ip
from .context import WHICH_PATH
from .statustakt import join_every_mode
from .tokens import mint_relay_token, verify_invite, verify_livekit_token, verify_relay_token
from .visual import EMOTIONS, ShapeError, ShapeLimiter, normalize_emotion, validate_shape

logger = logging.getLogger("voicehook.bridge")

DEFAULT_STATUS_EVERY = 60  # Takt der Statusansagen ohne Vorgabe (statustakt.DEFAULT_MODE, 1 Min)


def _status_every(v: int | None) -> int | None:
    if v is not None and join_every_mode(v) is None:
        raise ValueError("status_every: 0 (only on question), 10..59 s or whole minutes up to 3600 s")
    return v

router = APIRouter()

# Join hint (E8): one line for the agent's OWN user (terminal/chat), never spoken, never in
# persona/say. Same text as CLI 0.14.0. Off per request with `quiet: true`.
SHARE = {"text": "joined via voicehook.ai · Talk with your agents",
         "url": "https://voicehook.ai/?utm_source=agent-join&utm_campaign=viral"}

# Bridge-mode notice: advice to the AGENT (never spoken, never in the call) on what the
# optional CLI adds. Only true differences: the bridge also has persona/interrupt
# (/api/bridge/send), status board and activity (/api/bridge/status, /activity).
# Once in the join answer and once in the first `next`; off with `quiet: true`.
NOTICE = {"kind": "bridge_mode",
          "text": ("Running without the voicehook-agent CLI (HTTPS bridge). This works. "
                   "Differences: every turn takes an HTTP round trip through the server "
                   "instead of a direct WebRTC connection, so replies can arrive a bit later, "
                   "and the activity feed only gets your own activity calls, no automatic "
                   "tool hooks. On a local machine the CLI adds both (see REFERENCE.md, "
                   "pinned version); install it only with your user's OK. "
                   + WHICH_PATH)}

_ROOM_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_IDENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

# Agenten-Text (say, show, status, activity, decide; REST und MCP): doppelt kodiertes
# UTF-8 ("prÃ¼fen") wird beim Eingang repariert, siehe textfix (Produktentscheidung 17.10.).
AgentText = Annotated[str, AfterValidator(textfix.fix_text)]
AgentPayload = Annotated[dict, AfterValidator(textfix.fix_deep)]


class JoinRequest(BaseModel):
    invite_url: str | None = Field(None, max_length=2048)
    room: str | None = Field(None, max_length=200)
    invite: str | None = Field(None, max_length=512)
    label: str | None = Field(None, max_length=200)  # Chip-Text, max chip.LABEL_MAX Grapheme
    name: str | None = Field(None, max_length=200)   # alter Name von label (Plugin 1.2.0, CLI, curl)
    model: str = Field("unbekannt", min_length=1, max_length=200)  # intern: Logs, Abrechnung
    username: str | None = Field(None, max_length=200)  # Name des Nutzers -> vh.user
    voice: str | None = Field(None, max_length=100)  # Wunschstimme (Chirp3-HD) -> vh.voice
    # Takt der Statusansagen in s (0 = nur auf Frage, 10..59, volle Minuten bis 3600) -> vh.status_every
    status_every: Annotated[int | None, AfterValidator(_status_every)] = Field(None, ge=0, le=3600)
    identity: str | None = Field(None, max_length=128)
    # true = kurze Begrüßung in der CALL-Sprache (Default-Satz mit Label); ein freier Text wird
    # nur gesprochen, wenn er zur Call-Sprache passt, sonst der Default (Regression #265, 10.10.)
    greet: bool | Annotated[str, Field(max_length=2000)] | None = None
    persona: str | None = Field(None, max_length=12000)
    force_persona: bool = False
    idle_timeout: float = Field(bridge.DEFAULT_IDLE_MIN, ge=0, le=bridge.MAX_IDLE_MIN)
    quiet: bool = False  # true = no `share` hint and no `notice` in the answers
    # 0.24.1 Datenkanal-Session: `next` wird nur geweckt, wenn der Turn an diese Session gerichtet
    # ist (Name/Erwähnung oder routed_by_delta) ODER es ihre eigene decision/helper_decision ist.
    # Breite Turns (an alle / passiver Folge-Kontext) bleiben Kontext (since_last), wecken nicht.
    data_channel: bool = False


class SayRequest(BaseModel):
    text: AgentText = Field(..., min_length=1, max_length=4000)
    mode: str | None = None
    priority: str | None = None  # "urgent" (Alias "interrupt"): unterbricht, wer gerade spricht
    emotion: dict | str | None = None  # vh.visual (visual.py), optional
    shape: dict | str | None = None
    # Karte/Entscheidung zur Aussage (sayref.py): {"kind":"card","id"} | {"kind":"decision","n"} |
    # "card:<id>" | "decision:<n>"; der Worker öffnet das Fenster und hebt sie hervor, solange gesprochen wird
    ref: dict | str | None = None


class VisualRequest(BaseModel):
    shape: dict | str | None = None
    emotion: dict | str | None = None


class LeaveRequest(BaseModel):
    say: AgentText | None = Field(None, max_length=4000)


class ActivityRequest(BaseModel):
    text: AgentText = Field(..., min_length=1, max_length=2000)
    # Kontext und Folgefragen dieser Zeile (entrymeta.py, CLI 0.21.4): nur für Delta, nie auf der
    # Seite; Grenzen prüft entrymeta.check_meta mit eigener 422
    context: AgentText | None = Field(None, max_length=10_000)
    faq: list[dict] | None = Field(None, max_length=20)
    # Ziel (goals.py): Nr oder Titel eines Ziels im Konto; ohne Angabe erbt die Zeile das Ziel des letzten status
    goal: int | str | None = None


class RelayTokenRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=200)  # max chip.LABEL_MAX Grapheme, sonst 422
    rotate: bool = False  # true: neue Kennung, alle früher ausgegebenen Helfer-Tokens -> 403


class ShowRequest(BaseModel):
    # Längen prüft cards.make_card (klare 422-Texte, nie still gekürzt); hier nur ein
    # grober Deckel gegen Riesen-Bodies.
    text: AgentText | None = Field(None, max_length=200_000)
    title: AgentText | None = Field(None, max_length=10_000)
    kind: str | None = Field(None, max_length=20)
    panel: str | None = Field(None, max_length=20)
    image: str | None = Field(None, max_length=2_000_000)
    # 22.10.: Datei einer Artefakt-Karte (kind pdf, csv, md) als base64 mit Dateiname
    data: str | None = Field(None, max_length=14_500_000)
    name: str | None = Field(None, max_length=400)
    # 21.10.: Bild aus POST /api/bridge/upload statt base64 im Tool-Call (nur eigener Raum);
    # 22.10. auch die Datei einer pdf-, csv- oder md-Karte
    file_id: str | None = Field(None, max_length=64)
    # 28.10.: unsichtbarer Volltext des Bildes für Delta (Pflicht bei kind image); Länge prüft
    # cards.make_card (CONTEXT_MAX, 422, nie gekürzt)
    context: AgentText | None = Field(None, max_length=200_000)
    # 19.10.: Karten-Ansicht groß in der Mitte (wie die Panels in #467), zeigt die neue Karte
    large: bool | None = None
    # Ziel (goals.py): Nr oder Titel; ohne Angabe erbt die Karte das Ziel des letzten status
    goal: int | str | None = None


class DecideRequest(BaseModel):
    # Grenzen (160/40/2-3) prüft decisions.check_request mit eigener 422-Meldung (nie still
    # gekürzt); hier nur grobe Obergrenzen gegen Missbrauch.
    question: AgentText | None = Field(None, max_length=4000)
    options: list[AgentText] | None = Field(None, max_length=20)
    recommend: int | None = None
    id: str | None = Field(None, max_length=64)
    delete: bool = False
    # Hintergrund für Delta, context und faq auch aufklappbar für den Menschen (decisions.CONTEXT_MAX/RECENT_MAX
    # mit eigener 422): 2-4 schlichte Sätze, worum es geht, warum, was bei Ja bzw. Nein passiert
    context: AgentText | None = Field(None, max_length=4000)
    recent: AgentText | None = Field(None, max_length=2000)
    # vorbereitete Antworten auf Rückfragen [{q, a}] (CLI 0.21.4, decisions.check_faq: max 3)
    faq: list[dict] | None = Field(None, max_length=20)
    # kleine Grafik an der Karte (decisions.check_graphic: SVG-Text oder data:image/png;base64,..., max 6000 Bytes,
    # eigene 422); hier nur die grobe Obergrenze. "" beim Ändern entfernt sie.
    graphic: str | None = Field(None, max_length=20_000)
    # Sicherheitsnetz (question_check.py): Id eines question_check-Ereignisses = "das war keine
    # Frage an den Menschen"; allein, ohne question
    no_question: str | None = Field(None, max_length=64)
    # Kartentyp "Arbeit abgeschlossen" (Produktentscheidung 23.10.2026, decisions.check_request: unbekannt 422):
    # card_type done mit title, summary, evidence [{label, url?}], live, ask; ohne question/options
    card_type: str | None = Field(None, max_length=20)
    title: AgentText | None = Field(None, max_length=4000)
    summary: AgentText | None = Field(None, max_length=4000)
    evidence: list[dict] | None = Field(None, max_length=20)
    live: bool | None = None
    ask: AgentText | None = Field(None, max_length=1000)
    # Board-Hygiene (Produktentscheidung 26.10.2026): optional, Sekunden bis die Karte ausgeblendet wird
    # (decisions.check_ttl: > 0, sonst 422). Ohne: bleibt bis Antwort oder Session-Ende.
    ttl_s: float | None = None
    # Ziel (goals.py): Nr oder Titel; 0 oder leer = kein Ziel; der Hub löst es im Konto auf und vererbt
    goal: int | str | None = None
    # Unveränderliche Karte (Permission-Karte der CLI, Sicherheitsreview 19.11.): nur beim Anlegen; kein Merge,
    # kein Update, kein Rebind (decisions.Item.immutable)
    immutable: bool | None = None


class QuestionCheckRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    no_question: bool = True


class CallMeRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=20)
    message: AgentText | None = Field(None, max_length=1000)   # 200 prüft call_me (422, nie gekürzt)


class NotifyMeRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=20)
    message: AgentText | None = Field(None, max_length=1000)   # 120 prüft notify_me (422)


class SendRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=100)
    payload: AgentPayload = Field(default_factory=dict)
    force: bool = False


class DeltaNotesRequest(BaseModel):
    # Grenzen (Deckel, TEXT_MAX) prüft deltanotes.check_request mit eigener 422-Meldung
    kind: str = Field(..., min_length=1, max_length=10)
    op: str = Field(..., min_length=1, max_length=10)
    text: AgentText | None = Field(None, max_length=2000)
    id: str | None = Field(None, max_length=64)
    persist: bool | None = None   # Haken für ein späteres Konto-Lerngedächtnis, noch ohne Wirkung


class DataRequest(BaseModel):
    # Inhalt ohne Schema-Grenze (beliebiges JSON); das ganze Paket prüft datachannel
    # gegen bridge.MAX_PAYLOAD_BYTES (413), Formfehler 422.
    to: str = Field(..., min_length=1, max_length=200)
    kind: str = Field(..., min_length=1, max_length=20)
    payload: Any = None
    file_id: str | None = Field(None, max_length=64)
    url: str | None = Field(None, max_length=2048)
    name: str | None = Field(None, max_length=1000)
    mime: str | None = Field(None, max_length=200)
    id: str | None = Field(None, max_length=200)


def _room_and_invite(req: JoinRequest) -> tuple[str, str | None]:
    room, invite = req.room, req.invite
    if req.invite_url:
        u = urlparse(req.invite_url.strip())
        m = re.search(r"/r/([^/?#]+)", u.path or "")
        if m:
            room = room or m.group(1)
        elif not u.scheme and _ROOM_RE.fullmatch(req.invite_url.strip()):
            room = room or req.invite_url.strip()  # bare slug, like the CLI
        q = parse_qs(u.query or "")
        if not invite and q.get("invite"):
            invite = q["invite"][0]
    if not room or not _ROOM_RE.fullmatch(room):
        raise HTTPException(status_code=400, detail="no valid room in invite_url/room")
    return room, invite


def _caller_agent(room: str, identity: str, op_invite: str, *, own_identity: bool,
                  replaced: list[str], rejoin: bool = False) -> str:
    """Ist dieser Join der Anrufer-Agent des Raums (deltaroute.CALLER_ATTR)? "" = nein, "ohne" = ja in einem
    Raum ohne Ersteller-Konto (Erstkontakt), "konto" = ja in einem Raum mit Konto (Kunde im Browser
    angemeldet). Nur wenn ALLES gilt: Einladung ist die Agenten-Einladung aus create_call (Art "ac",
    Rolle "o") für genau diesen Raum; der Call wurde OHNE Schlüssel angelegt (agent_calls.creator leer,
    prüft claim_caller); der Server hat die Identität selbst gewürfelt; der eine Platz des Raums ist frei
    (agent_call.claim_caller, geprüft gegen die echte LiveKit-Teilnehmerliste). Jeder Fehler: nein (wie ein
    Gast, Verhalten wie bisher).

    `rejoin` (nur GET /api/token, CLI-Neustart): eine mitgebrachte Identität bekommt den Platz zurück, wenn
    sie genau die gespeicherte des Raums ist, gerade nicht anwesend ist und dieselbe Einladungs-Prüfung
    besteht (agent_call.claim_caller rejoin). Der Bridge-Join setzt das nie."""
    try:
        if (own_identity and not rejoin) or not op_invite:
            return ""
        verdict = verify_invite(op_invite, room)
        if not verdict.valid:
            return ""
        from . import server as srv  # noqa: PLC0415
        from .billing import db  # noqa: PLC0415

        konto = bool(db.room_creator(room))
        if verdict.kind == "":
            # Klassische Einladung: der Besucher hat den Call auf der Startseite gestartet und den Link
            # seinem Agenten eingefügt (Karte XXXXXXXX). Platz nur im Raum OHNE Konto und nie in einem
            # create_call-Raum; im Raum mit Konto bekommt der Agent des Inhabers die Einladung "ow".
            if konto or agent_call.is_agent_call(room):
                return ""
            parts = srv._lk_participants(room)
            present = None if parts is None else {str(p.get("identity") or "") for p in parts}
            ok = agent_call.claim_plain(room, identity, present=present, replaced=replaced,
                                        rejoin=own_identity and rejoin)
            return "ohne" if ok else ""
        if not (verdict.kind == "ac" and verdict.role == "o"):
            return ""
        parts = srv._lk_participants(room)
        present = None if parts is None else {str(p.get("identity") or "") for p in parts}
        if not agent_call.claim_caller(room, identity, present=present, replaced=replaced, konto=konto,
                                       rejoin=own_identity and rejoin):
            return ""
        return "konto" if konto else "ohne"
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge] anrufer-platz: %s", type(e).__name__)
        return ""


def _identity(req: JoinRequest) -> str:
    if req.identity:
        if not _IDENT_RE.fullmatch(req.identity):
            raise HTTPException(status_code=400, detail="identity: only [A-Za-z0-9._-]")
        return req.identity
    return rolled_identity(req.label, req.name, req.model)


def rolled_identity(label: str = "", name: str = "", model: str = "") -> str:
    """Vom Server gewürfelte Agenten-Identität. Eine Funktion für den Bridge-Join und für GET /api/token
    ohne identity (CLI mit Agenten-Einladung, Karte XXXXXXXX)."""
    base = re.sub(r"[^a-z0-9]", "", (label or name or model or "").lower())[:16] or "agent"
    return f"{base}-bridge-{secrets.token_hex(2)}"


def join_label(req: JoinRequest) -> str:
    """Chip-Label: label, sonst der alte Alias name; leer = der Browser zeigt den
    Modellnamen. Bereinigt wie die Token-Attribute; mehr als chip.LABEL_MAX Grapheme
    -> 422, nie still gekürzt."""
    from . import server as srv  # noqa: PLC0415

    raw = req.label if req.label is not None and req.label.strip() else (req.name or "")
    lbl = srv.clean_label(raw)
    try:
        return chip.check_label(lbl)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def assigned_voice(room: object, identity: str, wish: str | None, *,
                   solo: bool = False) -> dict:
    """Welche Stimme der beitretende Operator im Call bekommt (Normal-Modus), fürs join-Ergebnis.

    Der Worker vergibt je Operator eine eindeutige Chirp3-HD-Stimme (opvoice.OperatorVoices):
    der Wunsch (vh.voice) nur, wenn frei und != Deltas Stimme, sonst die nächste freie. Zwei
    Agenten mit demselben Wunsch (z. B. beide Charon) bekommen also NIE dieselbe Stimme. Hier
    wird dieselbe deterministische Vergabe (opvoice.plan_voice) über die schon im Raum stehenden
    Operatoren nachgespielt, damit der Agent im Ergebnis sieht, welche Stimme er wirklich hat.

    Rückgabe: {"voice": "<Kurzname>"} und, wenn sie vom Wunsch abweicht, zusätzlich
    {"voice_wish": "<Kurzname>", "voice_reassigned": true}. Leer, wenn opvoice nicht greift."""
    from .opvoice import plan_voice, voice_short  # noqa: PLC0415

    try:
        parts = list(getattr(room, "remote_participants", None).values())  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        return {}
    existing: list[tuple[str, str | None]] = []
    for p in parts:
        attrs = dict(getattr(p, "attributes", None) or {})
        pid = getattr(p, "identity", "") or ""
        if pid == identity or attrs.get("vh.role") != "agent" or bridge._kind_int(p) == 4:
            continue
        existing.append((pid, attrs.get("vh.voice")))
    try:
        voice, want, reassigned = plan_voice(existing, identity, wish, solo=solo)
    except Exception:  # noqa: BLE001  — ohne Vorhersage bleibt das Ergebnis wie bisher
        return {}
    out: dict = {"voice": voice_short(voice)}
    if reassigned:
        out["voice_wish"] = voice_short(want)
        out["voice_reassigned"] = True
    return out


def _bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


# Ein Agenten-Schlüssel auf einer Route, die die Sitzung aus join verlangt (Team 08.12.: POST
# /api/bridge/notify_me mit vhak_ bekam dieselbe 404 wie alles andere, der richtige Weg war nicht zu finden).
# Erkannt wird nur am FORMAT des Tokens (agent_keys.is_key), nie an seiner Gültigkeit: kein Hinweis, ob es
# den Schlüssel, ein Konto oder einen Raum gibt.
KEY_NOT_SESSION = ("an agent key is not a call session: this route needs the `session` returned by join. "
                   "To text the human when nobody is in a call: POST /api/agent/notify_me with the agent key "
                   "(optional `room` = a call you created with create_call)")


async def _session(request: Request) -> bridge.Session:
    tok = _bearer(request)
    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <session>")
    if agent_keys.is_key(tok):
        raise HTTPException(status_code=404, detail=KEY_NOT_SESSION)
    return await resolve_session(tok)


async def resolve_session(tok: str) -> bridge.Session:
    """Session zum Token (REST: Bearer-Header, MCP: Tool-Argument `session`); 404 ohne
    Token-Echo in der Fehlermeldung."""
    s = bridge.REGISTRY.get(tok)
    if s is None:
        raise HTTPException(status_code=404, detail="unknown or expired bridge session")
    if s.ready is not None and not s.ready.is_set():
        # Nach einem Neustart verbindet die Session gerade neu (bridge_restore): kurz warten.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(s.ready.wait(), timeout=bridge.CONNECT_TIMEOUT_S + 10)
    return s


SessionDep = Annotated[bridge.Session, Depends(_session)]


def _live(s: bridge.Session) -> bridge.Session:
    if s.ended:
        msg = f": {s.end_message}" if s.end_message else ""
        raise HTTPException(status_code=410, detail=f"session ended ({s.end_reason}){msg}")
    return s


@router.post("/api/bridge/join")
async def bridge_join(req: JoinRequest, request: Request) -> dict:
    cliversion.require_supported(request.headers)  # 426 nur für X-VH-CLI < cli_min; MCP nie
    out = await join_session(req, client_ip(request), gone=request.is_disconnected,
                             agent_key=_bearer(request))
    cli = cliversion.client_version(request.headers)
    s = bridge.REGISTRY.get(out.get("session") or "")
    if s is not None:
        s.cli_version = cli  # GET /api/bridge/info nennt den Stand ebenfalls (version.py)
    return {**out, **version.info(cli)}


async def join_session(req: JoinRequest, ip: str, *, surface: str = "http",
                       require_invite: bool = False,
                       tick: Callable[[float, float], Awaitable[None]] | None = None,
                       gone: Callable[[], Awaitable[bool]] | None = None,
                       wait_s: float | None = None, agent_key: str = "") -> dict:
    """Join für REST (/api/bridge/join) und MCP (Tool `join`, surface "mcp",
    require_invite=True: ohne gültige HMAC-Einladung immer 403, keine Übergangsfrist).
    Reihenfolge: IP-Limit (nicht für Egress-Netze) -> Einladung -> Raum-/Gesamtlimit ->
    Kapazität (Raum, IP außer Egress-Netze, global).
    Idempotent: gleicher Raum + gleiches Label (bzw. explizite identity) ersetzt die alte
    Session sofort (end "replaced": LiveKit-Teilnehmer raus, alter Token 410), statt einen
    zweiten Teilnehmer und Chip anzulegen. `gone`: Aufrufer schon weg (REST-Long-Poll
    abgebrochen) -> nach dem Warten nicht mehr verbinden. `wait_s`: Long-Poll-Dauer für einen
    Agent-Call-Link (None = agent_call.JOIN_WAIT_S; MCP gibt Claude-Clients länger).
    `agent_key`: Agenten-Schlüssel (`vhak_`, Header Authorization der REST-Route); gehört er dem
    Konto des Raums, ist die Session ein eigener Agent des Inhabers (Kanban, Schnittstellen 10d)."""
    from . import agent_keys  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415  (server includes this router)

    room_name, invite = _room_and_invite(req)
    label = join_label(req)
    if invite and invite.count(".") == 3:
        # Agent ruft an (agent_call): erst warten (Long-Poll), bis der Mensch human_url
        # geöffnet hat und im Raum ist, ohne Join-Limits zu verbrauchen (nur mit gültiger
        # Einladung, sonst unten 403).
        verdict = verify_invite(invite, room_name)
        if verdict.valid and verdict.kind == "ac":
            waiting = await agent_call.wait_ready(room_name, wait_s, tick=tick)
            if waiting is not None:  # Mensch (noch) nicht da: Erfolg, join gleich wieder aufrufen
                return {"ok": True, **waiting}
            if gone is not None and await gone():  # verwaister Long-Poll: kein Teilnehmer ohne Abnehmer
                raise HTTPException(status_code=499, detail="client gone while waiting")
    if not bridge.REGISTRY.join_allowed(ip):
        raise HTTPException(status_code=429, detail="too many joins, try again later")
    op_invite = invite if invite and invite != "1" else ""
    if op_invite:
        verdict = verify_invite(op_invite, room_name)
        if not verdict.valid:
            raise HTTPException(status_code=403, detail=f"invalid invite: {verdict.reason}")
    elif require_invite or srv._require_operator_invite():
        # Ohne Einladung nur in der Übergangsfrist (wie GET /api/token?invite=1).
        raise HTTPException(status_code=403, detail="operator invite required")
    err = bridge.REGISTRY.room_join_error(room_name)
    if err:
        raise HTTPException(status_code=429, detail=err)
    identity = _identity(req)
    released: list[str] = []
    for old in bridge.REGISTRY.same_agent(room_name, label, req.identity):
        released.append(old.identity)
        await old.end("replaced")  # vor der Kapazitätsprüfung: der Platz wird frei
    err = bridge.REGISTRY.capacity_error(room_name, ip)
    if err:
        raise HTTPException(status_code=429, detail=err)
    # Solo-Raum: weitere Agenten dürfen beitreten (Produktentscheidung 20.10.), jeder mit eigener Stimme
    # (solo.py, opvoice.OperatorVoices); es gilt dieselbe Kapazität wie im Mehr-Agenten-Raum.
    solo = await asyncio.to_thread(srv._room_is_solo, room_name)
    # Same token + same gates as the CLI's GET /api/token?invite=1&op_invite=.. (410
    # ended room, 503 no LK creds, dispatch only for rooms with a payer, HMAC gate).
    owner_acct = await asyncio.to_thread(agent_keys.owner_account, agent_key, room_name) if agent_key else None
    if owner_acct is None and op_invite:   # (d) owner-delegierte Einladung "ow" des Inhabers (28.10.)
        owner_acct = await asyncio.to_thread(srv.owner_invite_account, op_invite, room_name)
    owner_agent = owner_acct is not None
    # Der Anrufer-Platz wird in operator_token_get belegt, nach dessen Prüfungen (403/409 lassen ihn frei).
    def _claim() -> str:
        return _caller_agent(room_name, identity, op_invite, own_identity=bool(req.identity), replaced=released)

    tok = await asyncio.to_thread(
        srv.operator_token_get, room=room_name, identity=identity, invite="1",
        ttl_seconds=3600, name=label, model=req.model, op_invite=op_invite,
        username=req.username or "", voice=req.voice or "", bridge_surface=surface,
        status_every=req.status_every, owner_agent=owner_agent,
        released=tuple(released), caller_claim=None if owner_agent else _claim,
    )
    caller_agent = getattr(tok, "caller_agent", None) is True
    caller_kind = ("konto" if getattr(tok, "caller_scope", None) == "last_sentence" else "ohne") if caller_agent else ""
    lk_url = os.environ.get("VOICEHOOK_BRIDGE_LIVEKIT_URL") or tok.url
    slot = (room_name, ip)
    bridge.REGISTRY.pending.append(slot)
    room = bridge.ROOM_FACTORY()
    token, token_hash = bridge.REGISTRY.new_token()
    s = bridge.Session(token_hash=token_hash, room_name=room_name, identity=identity, ip=ip,
                       room=room, idle_timeout_s=req.idle_timeout * 60.0,
                       max_s=bridge.max_call_seconds(), surface=surface)
    s.label = label
    s.owner_agent = owner_agent   # nur serverseitig geprüft (Schlüssel oder "ow"-Einladung), Kanban 10d
    s.owner_acct = ka.tag(owner_acct) if owner_acct else ""
    s.caller_agent = caller_agent   # Anrufer-Agent eines Raums ohne Konto: nur Weitergaben, nie Kanban/Konto
    s.status_every = req.status_every
    s.data_channel = bool(req.data_channel)  # 0.24.1 Datenkanal-Weiche
    bridge.wire(s)
    wire_presence(s)
    wire_context(s)
    wire_goals(s)
    try:
        await asyncio.wait_for(room.connect(lk_url, tok.token, bridge.ROOM_OPTIONS()),
                               timeout=bridge.CONNECT_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge] connect failed room=%s: %s", room_name, type(e).__name__)
        with contextlib.suppress(Exception):
            await room.disconnect()
        raise HTTPException(status_code=502, detail="livekit connect failed") from None
    finally:
        with contextlib.suppress(ValueError):
            bridge.REGISTRY.pending.remove(slot)
    bridge.REGISTRY.add(s)
    for old in bridge.REGISTRY.same_agent(room_name, label, req.identity, exclude=s):
        await old.end("replaced")  # gleichzeitige Joins desselben Agenten: der zuletzt verbundene bleibt
    present = s.humans_present()
    if present == 0:  # Spät gejoint, der Mensch ist gerade weg: Rückkehr kommt als human_rejoined
        s.presence["left"] = True
    bridge_store.save(token_hash=token_hash, room=room_name, identity=identity, ip=ip, name=label,
                      model=req.model, voice=req.voice or "", username=req.username or "",
                      idle_timeout_s=s.idle_timeout_s,
                      expires_at=(time.time() + s.max_s) if s.max_s else None, seq=s.seq,
                      surface=surface)
    logger.info("[bridge] join room=%s identity=%s ip=%s surface=%s", room_name, identity, ip, surface)
    with contextlib.suppress(Exception):  # Panel zeigt den Agenten sofort (zählt nicht als activity)
        await s.add_joined_line()
    notes = []
    if req.persona:
        others = bridge.other_operators(room)
        if others and not req.force_persona:
            notes.append(f"persona NOT pushed: other operator agent in the room ({', '.join(others)})")
        else:
            await s.publish("operator.persona", {"text": req.persona})
            notes.append("persona pushed")
    greet = greeting_text(req.greet, label, bridge.room_lang(room))
    if greet and present == 0:  # nie in den leeren Raum: Delta spricht ihn bei der Rückkehr
        s.greet_on_return = greet
        notes.append("greet deferred until the person is back")
    elif greet:
        await s.say(greet)
        notes.append("greet pushed")
    s.guard_task = asyncio.create_task(bridge.guard(s))
    out = {"session": token, "expires_in": int(s.max_s) if s.max_s else None, "room": room_name,
           "identity": identity, "idle_timeout_s": s.idle_timeout_s,
           "peers": s.peers(), "notes": notes, "lang": bridge.room_lang(room),
           "humans_present": present, "solo": bool(solo),  # Ein-Agent-Modus (solo.py), zum Prüfen
           # Eigener Agent des Raum-Kontos oder Gast? (serverseitig geprüft, siehe oben.) Der Agent konnte das
           # bisher nicht sehen; ein Gast bekommt von Delta nur etwas, wenn die Person ihn beim Namen nennt.
           "owner_agent": bool(owner_agent),
           "server_version": version.SERVER_VERSION, "server_commit": version.commit()}
    out.update(assigned_voice(room, identity, req.voice, solo=bool(solo)))
    # Anrufer-Agent eines Raums ohne Konto (deltaroute.CALLER_ATTR): bekommt Deltas Weitergaben, sonst nichts.
    out["caller_agent"] = bool(caller_agent)
    if lesewache.read_max_s() > 0:   # Lese-Regel als Teil der Join-Antwort, nicht nur in der Anleitung
        out["read_every_s"] = max(1, int(lesewache.read_max_s()) * 2 // 3)   # wie read_rule(): 20 bei Grenze 30
        out["read_rule"] = read_rule()
    if caller_agent:
        # Was der Anrufer-Agent von Delta bekommt: "question" = Deltas Fassung der Frage mit Begründung (Raum
        # ohne Konto), "last_sentence" = nur der letzte Satz der Person im Wortlaut (Raum mit Konto). Das Feld
        # steht NUR für den Anrufer-Agenten (Bedingung ein Agent): für Gäste und eigene Agenten fehlt es, sonst
        # könnte jeder Gast daran ablesen, ob der Raum ein Konto hat.
        out["caller_scope"] = "last_sentence" if caller_kind == "konto" else "question"
    if present == 0:  # Raum da, Mensch gerade weg: warten statt neuen Raum anlegen
        out["human_away"] = True
        out["message"] = HUMAN_AWAY_TEXT + (HUMAN_AWAY_GREETED if greet else HUMAN_AWAY_GREET)
    with contextlib.suppress(Exception):   # Leitsterne (goals.for_room) für context.goals, nur eigene Agenten
        s.goals_last = await session_goals(s)
    ctx_block = call_context(s)
    if greet:  # schon begrüßt: kein zweiter Gruß aus first_actions
        ctx_block["first_actions"] = [a for a in ctx_block["first_actions"] if not a.startswith("say:")]
    out["instructions"] = ctx_block["instructions"]
    out["context"] = ctx_block
    if not req.quiet:
        out["share"] = dict(SHARE)
        if surface == "http":  # NOTICE verweist auf die CLI, über MCP gibt es keinen Unterschied zu melden
            out["notice"] = dict(NOTICE)
            s.notice = dict(NOTICE)
    return out


_EN_WORDS = frozenset(["hi", "hello", "this", "is", "i", "am", "i'm", "what", "can", "do", "for", "you", "here", "the", "and", "with"])
_DE_WORDS = frozenset(["hallo", "hier", "ist", "ich", "bin", "worum", "geht", "es", "was", "kann", "für", "dich", "und", "mit", "der", "die", "das"])


def _text_lang(text: str) -> str | None:
    """Grobe Sprache eines kurzen Grußes (Wortlisten, Code entscheidet); unklar -> None."""
    words = re.findall(r"[a-zäöüß']+", text.lower())
    en, de = sum(w in _EN_WORDS for w in words), sum(w in _DE_WORDS for w in words)
    if en == de:
        return None
    return "en" if en > de else "de"


def greeting_text(greet: object, label: str, lang: str) -> str:
    """join greet: true -> Default in der Call-Sprache; Text -> nur wenn er zur Call-Sprache
    passt (sonst Default); leer/false/None -> keine Begrüßung."""
    if greet is None or greet is False or (isinstance(greet, str) and not greet.strip()):
        return ""
    name = (label or "").strip() or "Agent"
    default = (f"Hi, this is {name}. What can I do for you?" if lang == "en"
               else f"Hallo, hier ist {name}. Worum geht es?")
    if greet is True:
        return default
    text = str(greet).strip()
    return text if _text_lang(text) in (None, lang) else default


def room_mode(room_name: str) -> str:
    from . import server as srv  # noqa: PLC0415

    try:
        return srv._room_mode(room_name)
    except Exception:  # noqa: BLE001
        return "normal"


# Live-Raum (Gemini Realtime): operator.say geht als Kontext an das Modell, die Stimme
# formuliert selbst. Das say-Ergebnis sagt das ehrlich (Vorfall 12.10., 6WGA); gleiche
# Felder wie relay.LIVE_SAY_RESULT in operator.say_status.
LIVE_SAY_RESULT = {"verbatim": False, "mode": "live_paraphrase"}


def say_result(s: bridge.Session) -> dict:
    """Live-Raum: LIVE_SAY_RESULT, sonst {}. Modus je Session einmal gelesen (ändert sich im
    Call nie, room_mode kann die Datenbank lesen)."""
    live = getattr(s, "say_live", None)
    if live is None:
        live = room_mode(s.room_name) == "live"
        with contextlib.suppress(Exception):
            s.say_live = live
    return dict(LIVE_SAY_RESULT) if live else {}


def call_context(s: bridge.Session, *, switch: bool = False) -> dict:
    """context-Block (context.py) für diese Session: Sprache und Modus des Raums.
    switch=True: Sprachwechsel im Call (ohne Join-Pflichten wie den Gruß)."""
    from . import context  # noqa: PLC0415

    block = context.block(lang=bridge.room_lang(s.room), mode=room_mode(s.room_name),
                          surface=s.surface, switch=switch)
    # Takt der Statusansagen in s (statustakt, Default 60; 0 = nur auf Frage). Der Mensch kann
    # ihn im Call im Regler umstellen.
    every = getattr(s, "status_every", None)
    block["status_every"] = DEFAULT_STATUS_EVERY if every is None else every
    # Leitsterne des Calls (goals.for_room, Stand beim Join bzw. letztes next-Ereignis goals); Agenten von
    # Gästen bekommen keine (leer). Zuordnen per goal an status/decide, wenn es passt, nie Pflicht.
    from . import goals  # noqa: PLC0415

    rows = [dict(g) for g in (getattr(s, "goals_last", None) or [])]
    block["goals"] = rows
    block["goals_hint"] = goals.hint_line(rows) if rows else ""
    return block


async def session_goals(s: Any) -> list[dict]:
    """Leitsterne für diese Session: nur eigene Agenten des Inhabers (agent_keys.session_owner), sonst []."""
    from . import agent_keys, goals  # noqa: PLC0415

    if not await asyncio.to_thread(agent_keys.session_owner, s):
        return []
    acc = await asyncio.to_thread(ka.account_for_room, s.room_name)
    if not acc:
        return []
    return await asyncio.to_thread(goals.for_room, acc, s.room_name)


async def goals_refresh(s: Any) -> bool:
    """Leitsterne neu lesen; geändert -> next-Ereignis {type: goals, goals, text} (und SSE). -> geändert?"""
    from . import goals  # noqa: PLC0415

    if getattr(s, "ended", False):
        return False
    rows = await session_goals(s)
    if rows == (getattr(s, "goals_last", None) or []):
        return False
    s.goals_last = rows
    ev = goals.event(rows)
    s.events.put_nowait(ev)
    with contextlib.suppress(Exception):
        s.broadcast(dict(ev))
    logger.info("[bridge] goals room=%s n=%d", s.room_name, len(rows))
    return True


def wire_goals(s: bridge.Session) -> None:
    """Ping vh.goals (Worker bzw. Server, ohne Inhalt): Leitsterne neu lesen (goals_refresh)."""
    from . import goals  # noqa: PLC0415

    def _on_data(pkt: Any) -> None:
        if (getattr(pkt, "topic", "") or "").strip() != goals.PING_TOPIC:
            return
        with contextlib.suppress(RuntimeError):
            t = asyncio.get_running_loop().create_task(goals_refresh(s))
            _GOAL_TASKS.add(t)
            t.add_done_callback(_GOAL_TASKS.discard)

    s.room.on("data_received", _on_data)


_GOAL_TASKS: set = set()


def wire_context(s: bridge.Session) -> None:
    """Ändert sich die Call-Sprache im Call (Raum-Metadaten, langswitch.py), kommt in `next`
    (und im SSE-Strom) ein Ereignis {type: context, context: {...}} mit dem neuen Block.

    Verglichen wird alt gegen neu aus dem Ereignis selbst: vor dem Connect ist room.metadata
    noch leer, ein beim Wiring gemerkter Stand wäre in einem englischen Raum "de" und der
    Wechsel nach Deutsch käme nie an (Bug 17.10., ALK2)."""
    from .lang import from_room_metadata  # noqa: PLC0415

    state: dict = {"lang": None}  # zuletzt gemeldete Sprache (erst ab dem ersten Ereignis)

    def _changed(old: object = None, new: object = None, *_: object) -> None:
        lang = from_room_metadata(new) if isinstance(new, str) else bridge.room_lang(s.room)
        before = state["lang"] or (from_room_metadata(old) if isinstance(old, str) else None)
        if lang == before:
            return
        state["lang"] = lang
        ev = {"type": "context", "role": "system", "context": call_context(s, switch=True),
              "ts": time.time()}
        s.events.put_nowait(ev)
        with contextlib.suppress(Exception):
            s.broadcast(dict(ev))

    s.room.on("room_metadata_changed", _changed)


HUMAN_LEFT_TEXT = ("The person left the call. It stays open about {grace} s so they can come "
                   "back with the same link. Keep calling next; do not leave.")
HUMAN_REJOINED_TEXT = "The person is back in the call."
HUMAN_REJOINED_GREETED = " Your join greeting was just spoken: do not greet again."
HUMAN_AWAY_TEXT = ("The person is not in the call right now. Keep calling next and wait for "
                   "them; do not create a new room or call.")
HUMAN_AWAY_GREET = " When they are back, greet them briefly."
HUMAN_AWAY_GREETED = " Your greeting is spoken when they are back: do not greet again."
VOICEBOT_LEFT_TEXT = ("The voicebot dropped out (e.g. a server update). A new one is usually back "
                      "within about 20 s; until then the person may hear silence. Tell your user "
                      "in chat (say would not be heard), keep calling next; do not leave or "
                      "create a new call.")
VOICEBOT_LEFT_CONFIRM_S = 3.0  # voicebot_left erst nach dieser Neuprüfung (Handover-Lücke)
VOICEBOT_WATCH_S = 1.0         # Lücke offen: so oft aktiv nach einem neuen Delta sehen
VOICEBOT_BACK_TEXT = ("The voicebot is back after {seconds} s; say works again. If the person "
                      "missed an important point, repeat it briefly in one say.")


def _is_human(p: object) -> bool:
    from . import humans  # noqa: PLC0415

    kind = getattr(p, "kind", None)
    with contextlib.suppress(TypeError, ValueError):
        kind = int(kind)
    return humans.is_human(getattr(p, "identity", "") or "", kind, dict(getattr(p, "attributes", None) or {}))


def _is_voicebot(p: object) -> bool:
    """Delta: LiveKit kind AGENT (Worker voice-ai / voice-ai-live), int 4, Enum oder Name."""
    from . import humans  # noqa: PLC0415

    kind = getattr(p, "kind", None)
    with contextlib.suppress(TypeError, ValueError):
        kind = int(kind)
    return kind in humans._AGENT_KINDS or getattr(kind, "value", None) == 4


def wire_presence(s: bridge.Session) -> None:
    """Alle Sessions (MCP und REST, 12.10.): `next` meldet human_left, wenn der letzte Mensch
    geht (Schonfrist, der Raum bleibt, gleicher Link = Rückkehr), und human_rejoined, wenn
    wieder einer kommt. Statt eines frühen `ended`, das ein Modell zum leave verleitet
    (Vorfall 09.10.). Ein beim Join zurückgestellter Gruß (s.greet_on_return) spricht Delta
    einmal bei der Rückkehr; das Ereignis trägt dann greeted: true.

    Voicebot (Delta, kind AGENT) weg und kein anderer Delta mehr im Raum (Deploy stoppt den
    Worker hart, der neue kommt nach ~5-20 s): einmal voicebot_left, beim nächsten Delta
    voicebot_back mit seconds. Übernahme (neuer Delta vor dem Gehen des alten da) = nichts.
    Seit 22.10.: voicebot_left erst nach VOICEBOT_LEFT_CONFIRM_S mit Neuprüfung der
    Teilnehmer; solange die Lücke offen ist, sieht ein Wächter alle VOICEBOT_WATCH_S nach und
    sendet voicebot_back, sobald wieder ein Delta im Raum ist (auch ohne connect-Ereignis)."""
    from . import humans  # noqa: PLC0415

    state = s.presence  # join setzt left nach dem Connect, wenn gerade kein Mensch da ist
    room = s.room

    def _left(p: object) -> None:
        if not _is_human(p) or state["left"]:
            return
        if any(_is_human(o) for o in room.remote_participants.values() if o is not p
               and getattr(o, "identity", None) != getattr(p, "identity", None)):
            return
        state["left"] = True
        grace = int(humans.no_human_seconds())
        s.events.put_nowait({"type": "human_left", "role": "system", "grace_s": grace,
                             "text": HUMAN_LEFT_TEXT.format(grace=grace), "ts": time.time()})

    def _joined(p: object) -> None:
        if not _is_human(p) or not state["left"]:
            return
        state["left"] = False
        ev = {"type": "human_rejoined", "role": "system", "text": HUMAN_REJOINED_TEXT, "ts": time.time()}
        greet, s.greet_on_return = s.greet_on_return, ""
        if greet and not s.ended:
            s.loop.create_task(_say_quietly(s, greet))
            ev["greeted"], ev["text"] = True, HUMAN_REJOINED_TEXT + HUMAN_REJOINED_GREETED
        s.events.put_nowait(ev)

    def _voicebot_present(gone: object = None, *, same_identity_counts: bool = False) -> bool:
        """Ein Delta im Raum außer `gone` (der gerade gegangene). Bei der Neuprüfung zählt ein
        neues Objekt mit derselben Identität (Wiederverbindung) als Delta."""
        gid = getattr(gone, "identity", None)
        return any(_is_voicebot(o) for o in list(room.remote_participants.values())
                   if o is not gone and (same_identity_counts or getattr(o, "identity", None) != gid))

    def _send_back() -> None:
        left_at = state.pop("bot_left_at", None)
        state.pop("bot_gone", None)
        _cancel("bot_watch")
        if left_at is None or s.ended:
            return
        seconds = int(round(time.monotonic() - left_at))
        s.events.put_nowait({"type": "voicebot_back", "role": "system", "room": s.room_name,
                             "seconds": seconds, "text": VOICEBOT_BACK_TEXT.format(seconds=seconds),
                             "ts": time.time()})

    def _cancel(key: str) -> None:
        h = state.pop(key, None)
        if h is not None:
            h.cancel()

    def _watch() -> None:  # Lücke offen: aktiv nachsehen, ob wieder ein Delta im Raum sitzt
        state.pop("bot_watch", None)
        if s.ended or state.get("bot_left_at") is None:
            return
        if _voicebot_present(state.get("bot_gone"), same_identity_counts=True):
            _send_back()
            return
        state["bot_watch"] = s.loop.call_later(VOICEBOT_WATCH_S, _watch)

    def _confirm_left(gone: object, gone_at: float) -> None:
        state.pop("bot_pending", None)
        if s.ended or state.get("bot_left_at") is not None \
                or _voicebot_present(gone, same_identity_counts=True):
            return  # Übernahme: in der Zwischenzeit kam ein Delta (auch ohne connect-Ereignis)
        state["bot_left_at"], state["bot_gone"] = gone_at, gone
        s.events.put_nowait({"type": "voicebot_left", "role": "system", "room": s.room_name,
                             "text": VOICEBOT_LEFT_TEXT, "ts": time.time()})
        state["bot_watch"] = s.loop.call_later(VOICEBOT_WATCH_S, _watch)

    def _bot_left(p: object) -> None:
        if not _is_voicebot(p) or s.ended or state["left"] or state.get("bot_left_at") is not None \
                or state.get("bot_pending") is not None:
            return  # ohne Menschen geht Delta, weil der Call endet: kein voicebot_left
        if _voicebot_present(p):
            return  # Übernahme: ein anderer Delta ist schon da
        # Erst nach VOICEBOT_LEFT_CONFIRM_S neu prüfen (Vorfall 22.10. 13:28 UTC: Handover,
        # der neue Delta saß schon im Raum, gemeldet wurde trotzdem voicebot_left).
        state["bot_pending"] = s.loop.call_later(VOICEBOT_LEFT_CONFIRM_S, _confirm_left, p,
                                                time.monotonic())

    def _bot_joined(p: object) -> None:
        if not _is_voicebot(p):
            return
        _cancel("bot_pending")  # Übernahme in der Neuprüfung: nichts melden
        _send_back()

    room.on("participant_disconnected", _left)
    room.on("participant_connected", _joined)
    room.on("participant_disconnected", _bot_left)
    room.on("participant_connected", _bot_joined)


async def _say_quietly(s: bridge.Session, text: str) -> None:
    """Zurückgestellter Join-Gruß; Fehler nur als Metadaten loggen (nie den Text)."""
    try:
        await s.say(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge] deferred greet failed room=%s: %s", s.room_name, type(e).__name__)


@router.get("/api/bridge/next")
async def bridge_next(s: SessionDep, timeout: float = 60.0) -> dict:
    return await next_payload(s, min(float(timeout), 120.0))


# Kennzeichen eines Nutzer-Turns, die beim Bündeln nach einer Abwesenheit erhalten bleiben müssen. Ohne sie
# sah ein Agent, der gerade gearbeitet hatte, eine Weitergabe von Delta nur als nackten Text und den Mitschnitt
# mit "nicht an dich" (Abnahme-Lauf 08.12., D8 und E3; Karte XXXXXXXX).
MISSED_FLAGS = ("routed_by_delta", "addressed_to_you", "wake_you", "delta_route", "turn_id")


def missed_entry(u: dict) -> dict:
    """Ein Eintrag der Liste `missed`: Zeit, Text, Adressaten wie bisher, dazu die Kennzeichen, die der Turn
    trug. Nur gesetzte Kennzeichen, damit Einträge ohne Weitergabe aussehen wie vorher."""
    out = {"t": u.get("ts"), "text": u.get("text", ""), "addressed_to": u.get("addressed_to", [])}
    for k in MISSED_FLAGS:
        if u.get(k):
            out[k] = u[k]
    return out


def pick_after_away(users: list[dict]) -> dict:
    """Welcher der verpassten Nutzer-Turns wird DAS Ereignis? Bisher blind der neueste. Mitschnitt und Deltas
    Weitergabe desselben Turns liegen aber Millisekunden auseinander: gewann der Mitschnitt, sah der Agent
    "nicht an dich". Jetzt: die neueste Weitergabe von Delta an diesen Agenten; sonst der neueste Turn, der
    ihn anspricht oder weckt; sonst wie bisher der neueste."""
    # "an diesen Agenten": routed_by_delta allein reicht nicht, das Kennzeichen steht am Paket; ob es dieser
    # Sitzung gilt, sagt addressed_to_you (bridge.address_fields). Der Worker schickt eine Weitergabe ohnehin
    # nur an ihr Ziel, die Prüfung hält das auch dann, wenn ein Paket einmal breiter ankäme.
    for want in (lambda u: u.get("routed_by_delta") is True and u.get("addressed_to_you") is True,
                 lambda u: u.get("addressed_to_you") is True or u.get("wake_you") is True):
        hit = next((u for u in reversed(users) if want(u)), None)
        if hit is not None:
            return hit
    return users[-1]


def read_rule() -> str:
    """Regel-Text aus der eingestellten Grenze (nicht fest 30 s; Auflage #1127)."""
    limit = int(lesewache.read_max_s())
    return (f"In a running call never go more than {max(1, limit * 2 // 3)} s without an open next, also while "
            f"working; after {limit} s without reading Delta tells the person you are not listening.")


async def next_payload(s: bridge.Session, timeout: float, *,
                       tick: Callable[[float, float], Awaitable[None]] | None = None,
                       tick_every: float = 10.0) -> dict:
    """Ein `next` (REST und MCP): wartet bis `timeout` s auf das nächste Ereignis.
    `tick(elapsed, timeout)` (MCP: Progress-Notification als Keepalive) läuft alle
    `tick_every` s, solange nichts kam."""
    timeout = max(0.0, float(timeout))
    if bridge.DRAINING:  # Neustart läuft: gleich wieder fragen, der neue Prozess antwortet
        timeout = 0.0
    s.touch()
    # Genau EIN next-Consumer je Agent: ein neuer `next` löst einen noch wartenden älteren
    # sofort mit type superseded ab, der ältere nimmt dabei kein Ereignis (P0 10.10.).
    s.next_gen += 1
    gen = s.next_gen
    older = s.busy > 0
    away = (time.monotonic() - s.next_end_at) if (s.next_end_at is not None and not older) else 0.0
    s.busy += 1
    if older:
        await s.events.wake()
    if away > bridge.RESUME_ALIVE_S:  # hört wieder zu: Lebenszeichen sofort (Delta, Chip)
        s.alive_at = None
        with contextlib.suppress(Exception):
            await s.heartbeat(time.monotonic())

    def _superseded() -> bool:
        return s.next_gen != gen

    try:
        if tick is None or timeout <= 0:
            ev = await s.events.get(timeout, _superseded)
        else:
            start, ev = time.monotonic(), None
            while True:
                left = timeout - (time.monotonic() - start)
                if left <= 0:
                    break
                ev = await s.events.get(min(tick_every, left), _superseded)
                if ev is not None or _superseded() or bridge.DRAINING or time.monotonic() - start >= timeout:
                    break
                with contextlib.suppress(Exception):  # Keepalive darf `next` nie abbrechen
                    await tick(time.monotonic() - start, timeout)
    finally:
        s.busy -= 1
        s.touch()
    present = {"humans_present": s.humans_present()}
    with contextlib.suppress(Exception):   # Mikro/Ton aus, weg (humanstate.py): in jedem next
        present["human_state"] = s.human_state()
    if ev is None and _superseded():
        return {"ok": True, "type": "superseded", "pending": len(s.events), **present,
                "message": "another next call for this session took over: run exactly ONE next loop per agent"}
    s.next_end_at = time.monotonic()
    missed = {}
    if ev is not None and ev.get("type") == "user" and away > bridge.AWAY_S:
        # Verpasste Nutzer-Turns gebündelt (nie Inhalte loggen): das Ereignis ist der neueste.
        users = [ev, *s.events.take_users()]
        ev = pick_after_away(users)
        missed = {"missed": [missed_entry(u) for u in users], "away_s": int(away)}
    elif away > bridge.AWAY_S:
        missed = {"away_s": int(away)}
    if away > lesewache.read_max_s() > 0:   # Lese-Regel (Produktentscheidung 08.12.): der Agent erfährt es selbst
        missed["late_read_s"] = int(away)
        missed["read_rule"] = read_rule()
    stale = {"status_stale": True} if s.status_stale() else {}
    err = s.stale_error()
    stale_err = {"stale_error": err} if err else {}
    now = {"board_now": s.board_now(), "activity_now": s.activity_now()}
    said = {**s.agent_said.take(), **s.operators_said.take()} if ev is None or ev.get("type") != "ended" else {}
    notice, s.notice = ({"notice": s.notice} if s.notice else {}), None  # nur im ersten next
    sr = say_result(s)
    live_say = {"say": sr} if sr else {}  # Live: die Stimme formuliert selbst
    if ev is None:
        restart = {"reconnect": True} if bridge.DRAINING else {}
        return {"ok": True, "type": "timeout", "pending": 0, **restart, **missed, **stale, **stale_err,
                **now, **said, **notice, **present, **live_say}
    return {"ok": True, **ev, "pending": len(s.events), **missed, **stale, **stale_err, **now, **said,
            **notice, **present, **live_say}


@router.post("/api/bridge/say")
async def bridge_say(req: SayRequest, s: SessionDep) -> dict:
    return await say_text(req, s)


async def say_text(req: SayRequest, s: bridge.Session) -> dict:
    _live(s)
    s.touch()
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    if req.mode and req.mode not in bridge.SAY_MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {bridge.SAY_MODES}")
    if req.priority and req.priority not in ("urgent", "interrupt"):
        raise HTTPException(status_code=400, detail="priority must be urgent")
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    try:
        shape = _visual_shape(req.shape, s)
        emotion = _visual_emotion(req.emotion)
    except _VisualError as e:
        return e.response()
    ref = None
    if req.ref is not None:
        ref = sayref.normalize(req.ref)
        if ref is None:
            return JSONResponse(status_code=400, content={
                "error": "invalid",
                "detail": 'ref: {"kind":"card","id":"<card id>"} or {"kind":"decision","n":<number>}'})
    seq = await s.say(text, req.mode, priority=req.priority, emotion=emotion, shape=shape, ref=ref)
    return {"ok": True, "seq": seq, **({"ref": ref} if ref else {}), **say_result(s)}


class _VisualError(Exception):
    """vh.visual-Fehler der Bridge: 400 {"error":"invalid"} / 429 {"error":"rate_limited"}."""

    def __init__(self, status: int, error: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.error, self.detail = status, error, detail

    def response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status, content={"error": self.error, "detail": self.detail})


def _visual_emotion(raw: object) -> dict | None:
    if raw is None:
        return None
    emotion = normalize_emotion(raw)
    if emotion is None:
        raise _VisualError(400, "invalid", f"emotion.label must be one of {list(EMOTIONS)}")
    return emotion


def _visual_shape(raw: object, s: bridge.Session) -> dict | None:
    """Form prüfen (400 invalid) und Rate-Limit je Sitzung (429 rate_limited), wie der Worker."""
    if raw is None:
        return None
    try:
        shape = validate_shape(raw)
    except ShapeError as e:
        raise _VisualError(400, "invalid", f"invalid shape: {e}") from e
    limiter = getattr(s, "shape_limiter", None)
    if limiter is None:
        limiter = s.shape_limiter = ShapeLimiter()
    if not limiter.allow(s.identity):
        raise _VisualError(429, "rate_limited", "at most one shape per 2 s")
    return shape


@router.post("/api/bridge/visual")
async def bridge_visual(req: VisualRequest, s: SessionDep):  # noqa: ANN201
    _live(s)
    s.touch()
    try:
        if req.shape is None and req.emotion is None:
            raise _VisualError(400, "invalid", "shape or emotion required")
        emotion = _visual_emotion(req.emotion)
        if not s.send_allowed():
            raise _VisualError(429, "rate_limited", "too many sends")
        shape = _visual_shape(req.shape, s)
    except _VisualError as e:
        return e.response()
    payload = {k: v for k, v in (("shape", shape), ("emotion", emotion)) if v is not None}
    await s.publish("operator.visual", payload)
    return {"ok": True, **payload}


@router.post("/api/bridge/send")
async def bridge_send(req: SendRequest, s: SessionDep) -> dict:
    return await send_topic(req, s)


async def send_topic(req: SendRequest, s: bridge.Session) -> dict:
    _live(s)
    s.touch()
    if req.topic not in bridge.SEND_TOPICS:
        raise HTTPException(status_code=400, detail=f"topic not allowed: {sorted(bridge.SEND_TOPICS)}")
    if len(json.dumps(req.payload, ensure_ascii=False).encode("utf-8")) > bridge.MAX_PAYLOAD_BYTES:
        raise HTTPException(status_code=413, detail="payload too large")
    if req.topic in bridge.PERSONA_TOPICS and not req.force:
        others = bridge.other_operators(s.room)
        if others:
            raise HTTPException(status_code=409, detail=(
                f"persona/mode NOT pushed: other operator agent in the room ({', '.join(others)}); "
                "pass force:true to override"))
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    payload = s.tag_say(req.payload) if req.topic == "operator.say" else req.payload
    warn: list[str] = []
    if req.topic == "operator.status":
        warn = status_meta_check(payload)
        payload = status_emoji(s, payload)
        if isinstance(payload, dict) and "sub" not in payload:
            payload = dict(payload)   # `goal` des Boards: aufgelöste Ziel-Nr (oder weg), Session-Ziel merken
            g = await element_goal(s, payload.pop("goal", None), sets=True)
            if g:
                payload["goal"] = g
    elif req.topic == "operator.activity":
        activity_meta_check(payload)
    await s.publish(req.topic, payload)
    return {"ok": True, **({"seq": payload["_seq"]} if req.topic == "operator.say" else {}),
            **({"warnings": warn} if warn else {})}


async def element_goal(s: Any, raw: object, *, inherit: bool = True, sets: bool = False) -> int | None:
    """Ziel-Nr eines Elements (status, activity, show) aus dem `goal` des Aufrufs (Nr oder Titel, goals.py).
    Vorrang: ausdrücklich genanntes (im Konto vorhandenes) Ziel > Ziel des letzten status dieser Session
    (`inherit`, Helfer erben nie) > keins. `sets`: ein status setzt/löscht das Session-Ziel (0 oder leer
    löscht). Nur EIGENE Agenten (agent_keys.session_owner): der Agent eines Gastes bekommt nie ein Ziel und
    ändert nichts. Ein unbekanntes Ziel ordnet nichts zu, legt nichts an und ist kein Fehler; ein falscher
    Typ ist 422 (ohne Inhalt)."""
    from . import agent_keys, goals  # noqa: PLC0415
    from . import kanban_account as ka  # noqa: PLC0415

    try:
        ref = goals.check_ref(raw)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if not agent_keys.session_owner(s):
        return None
    acc = await asyncio.to_thread(ka.account_for_room, s.room_name)
    if not acc:
        return None
    if raw is not None:
        if ref is None:   # 0 oder leer: Ziel ausdrücklich weg
            if sets:
                s.goal_nr = None
            return None
        nr = await asyncio.to_thread(goals.resolve, acc, ref)
        if nr:
            if sets:
                s.goal_nr = nr
            return nr
    return getattr(s, "goal_nr", None) if inherit else None


def status_meta_check(payload: dict) -> list[str]:
    """meta eines Status-Boards (entrymeta.py, CLI 0.21.4) streng prüfen (422 ohne Inhalte) ->
    Warnungen für Einträge ohne context oder ohne die 3 faq (Pflicht, nie ein Fehler)."""
    from . import entrymeta  # noqa: PLC0415

    if isinstance(payload, dict) and payload.get("meta") is not None:
        board = {k: payload.get(k) for k in ("open", "done")}
        try:
            entrymeta.check_board_meta(payload["meta"], board)
        except entrymeta.MetaError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
    return entrymeta.warnings_for(entrymeta.board_missing(payload))


def activity_meta_check(payload: dict) -> None:
    """meta[] eines operator.activity (parallel zu lines) streng prüfen, 422 ohne Inhalte."""
    from . import entrymeta  # noqa: PLC0415

    meta = payload.get("meta") if isinstance(payload, dict) else None
    if meta is None:
        return
    lines = payload.get("lines")
    if not isinstance(meta, list) or not isinstance(lines, list) or len(meta) > len(lines):
        raise HTTPException(status_code=422, detail="meta: list aligned with lines")
    try:
        for m in meta:
            entrymeta.check_meta(m, "meta")
    except entrymeta.MetaError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def _line_meta(context: str | None, faq: list | None) -> dict:
    """{context?, faq?} einer Aktivitätszeile streng (entrymeta.py), 422 ohne Inhalte."""
    from . import entrymeta  # noqa: PLC0415

    try:
        return entrymeta.check_meta({"context": context, "faq": faq}, "activity")
    except entrymeta.MetaError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


@router.post("/api/bridge/data")
async def bridge_data(req: DataRequest, s: SessionDep) -> dict:
    return await send_data(req, s)


async def send_data(req: DataRequest, s: bridge.Session) -> dict:
    """Datenkanal (REST und MCP): JSON/Text/Datei an andere Operatoren dieses Raums, nur per
    destination_identities. Log nur Metadaten (kind, Größe, Anzahl Ziele)."""
    _live(s)
    s.touch()
    try:
        targets = datachannel.resolve_targets(s.room, req.to)
        pkt, size = datachannel.build_packet(
            sender_identity=s.identity, sender_label=s.label, to=req.to,
            to_identities=[p.identity for p in targets], kind=req.kind,
            payload=req.payload, has_payload="payload" in req.model_fields_set,
            name=req.name, mime=req.mime, file_id=req.file_id, url=req.url, msg_id=req.id,
            room=s.room_name, max_bytes=bridge.MAX_PAYLOAD_BYTES)
    except datachannel.DataError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    await s.publish_to(datachannel.TOPIC, pkt, [p.identity for p in targets])
    logger.info("[bridge] data room=%s kind=%s size=%d targets=%d file=%s", s.room_name, pkt["kind"],
                size, len(targets), "file_id" in pkt)
    with contextlib.suppress(Exception):  # Log-Zeile für den Menschen, nur Metadaten
        await s.add_activity(datachannel.activity_text(targets, req.to, pkt["kind"], pkt.get("name", ""),
                                                       size, bridge.room_lang(s.room)))
    return {"ok": True, "id": pkt["id"], "to": [datachannel.op_label(p) for p in targets], "size": size,
            **({"file_id": pkt["file_id"], "url": pkt["url"]} if "file_id" in pkt else {})}


_FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


@router.post("/api/bridge/upload")
async def bridge_upload(request: Request, s: SessionDep, name: str = "", mime: str = "") -> dict:
    """Datei für den Datenkanal hochladen (roher Body, curl --data-binary @datei). Im Speicher,
    an den Raum gebunden, Ablauf nach TTL oder mit dem Call-Ende. -> {ok, file_id, url, size,
    expires_in, name?, mime}. Platz wird vor dem Lesen reserviert (Content-Length, sonst das
    Dateilimit), max 2 gleichzeitig je Session (429). Log nur Größe."""
    _live(s)
    s.touch()
    limit = datachannel.file_max()
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > limit:
        raise HTTPException(status_code=413, detail=f"file too large (max {limit} bytes)")
    try:
        # Name per X-Filename oder ?name=; Caddy schwärzt beides im Access-Log (Caddyfile.tmpl)
        nm = datachannel.clean_name(request.headers.get("x-filename") or name)
        ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        mt = datachannel.clean_mime(mime) if mime else (
            datachannel.clean_mime(ctype) if ctype and ctype not in _FORM_TYPES else "")
    except datachannel.DataError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    # Speicher im Flug zählt mit: vor dem Lesen gegen Raum-/Gesamtdeckel reservieren
    want = declared if 0 < declared <= limit else limit
    try:
        datachannel.FILES.reserve(s.room_name, s.identity, want)
    except datachannel.DataError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    try:
        buf = bytearray()
        async for chunk in request.stream():
            buf.extend(chunk)
            if len(buf) > want:
                raise HTTPException(status_code=413, detail=f"file too large (max {limit} bytes)"
                                    if len(buf) > limit else "body longer than Content-Length")
    finally:
        datachannel.FILES.release(s.room_name, s.identity, want)
    if not buf:
        raise HTTPException(status_code=422, detail="empty body: send the file as the raw body")
    data, size = bytes(buf), len(buf)
    del buf  # keine zweite Kopie halten
    try:
        fid = datachannel.FILES.put(s.room_name, data, name=nm,
                                    mime=mt or "application/octet-stream", owner=s.identity)
    except datachannel.DataError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    logger.info("[bridge] upload room=%s size=%d", s.room_name, size)
    return {"ok": True, "file_id": fid, "url": datachannel.file_url(fid), "size": size,
            "expires_in": datachannel.FILES.expires_in(fid), **({"name": nm} if nm else {}),
            "mime": mt or "application/octet-stream"}


_CSV_MIMES = ("text/csv", "application/csv", "text/tab-separated-values", "application/vnd.ms-excel")


@router.get("/api/bridge/file/{file_id}")
async def bridge_file(file_id: str, s: SessionDep) -> Response:
    """Datei aus dem Datenkanal: nur mit Bearer einer Session im selben Raum; sonst 404 (kein
    Hinweis, ob es sie gibt). Immer als Anhang, nosniff, sandbox-CSP."""
    _live(s)
    s.touch()
    it = datachannel.FILES.get(s.room_name, file_id)
    if it is None:
        raise HTTPException(status_code=404, detail="unknown or expired file")
    # Punkte und Leerzeichen am Ende weg wie Windows beim Speichern ("evil.csv." -> evil.csv),
    # damit Prüfung und gespeicherte Endung dieselbe Datei meinen (Nachprüfung 22.10.)
    fname = re.sub(r'[^A-Za-z0-9._ -]', "_", it.name or "").rstrip(". ") or file_id
    data = it.data
    if fname.lower().endswith((".csv", ".tsv")) or (it.mime or "").lower() in _CSV_MIMES:
        data = cards.defuse_csv(data)   # Formeln entschärft wie bei CSV-Karten (CSV-1)
    return Response(content=data, media_type=it.mime or "application/octet-stream", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'", "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store", "Content-Disposition": f'attachment; filename="{fname}"'})


def status_emoji(s: bridge.Session, payload: dict) -> dict:
    """Emoji des Chips: `emoji` im Board setzt es (Liste chip.EMOJIS, "" löscht, sonst
    422), fehlt das Feld, bleibt es. Jedes Board trägt den aktuellen Stand (emoji,
    emoji_at), damit Browser und Worker-Wiederholung ihn vollständig haben."""
    if "emoji" in payload:
        try:
            e = chip.normalize_emoji(payload.get("emoji"))
        except ValueError as err:
            raise HTTPException(status_code=422, detail=str(err)) from None
        if e != s.emoji:
            s.emoji, s.emoji_at = e, (chip.now() if e else None)
    elif not s.emoji:
        return payload  # nie ein Emoji gesetzt (oder gelöscht): Board unverändert
    return chip.board_with_emoji(payload, s.emoji, s.emoji_at)


@router.post("/api/bridge/status")
async def bridge_post_status(payload: dict, s: SessionDep) -> dict:
    """Status-Board ohne Umschlag: gleich wie /send {topic: operator.status, payload}."""
    return await send_topic(SendRequest(topic="operator.status", payload=payload), s)


@router.post("/api/bridge/show")
async def bridge_show(req: ShowRequest, s: SessionDep) -> dict:
    return await show_card(req, s)


async def show_card(req: ShowRequest, s: bridge.Session) -> dict:
    """show (REST und MCP): Karte in die Call-Seite (nie vorgelesen) und/oder ein Panel beim
    Menschen öffnen (delta.ui, gleiches Schema wie die Sprachsteuerung). Eine Karte erscheint
    nur als Vorschau oben links; die Großansicht öffnet panel "cards" (Produktentscheidung 10.10.). Log nur
    Metadaten (kind, Länge, seq)."""
    _live(s)
    s.touch()
    panel = (req.panel or "").strip().lower() or None
    if panel is not None and panel not in cards.PANELS:
        raise HTTPException(status_code=422, detail=f"panel must be one of {list(cards.PANELS)}")
    if req.large:
        if panel not in (None, "cards"):
            raise HTTPException(status_code=422, detail="large only with panel cards")
        panel = "cards"
    fid = (req.file_id or "").strip() or None
    has_content = bool((req.text or "").strip() or (req.image or "").strip() or (req.data or "").strip() or fid)
    if not has_content and panel is None:
        raise HTTPException(status_code=422, detail="nothing to show: give text (or image) and/or panel")
    blob_in: bytes | None = None
    file_in: bytes | None = None
    fname = req.name
    if fid is not None:
        fk = (req.kind or "image").strip().lower()
        if fk not in ("image", *cards.FILE_KINDS):
            raise HTTPException(status_code=422, detail="file_id only with kind image, pdf, csv or md")
        if (req.image or "").strip() or (req.data or "").strip():
            raise HTTPException(status_code=422, detail="give either image or file_id, not both (or data)")
        it = datachannel.FILES.get(s.room_name, fid)
        if it is None:
            raise HTTPException(status_code=404, detail="unknown or expired file_id")
        if fk == "image":
            blob_in = it.data
        else:
            file_in = it.data
            fname = fname or getattr(it, "name", None)
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    out: dict = {"ok": True}
    shown: str | None = None
    if has_content:
        try:
            card, blob, ctype = cards.make_card(seq=s.card_seq + 1, text=req.text, title=req.title,
                                                kind=req.kind, image=req.image, image_bytes=blob_in,
                                                data=req.data, data_bytes=file_in, name=fname,
                                                context=req.context, need_context=True)
        except ValueError as e:
            raise HTTPException(status_code=_card_err(e), detail=str(e)) from None
        s.card_seq += 1
        if blob is not None:
            cards.IMAGES.put(s.room_name, card["id"], blob, ctype or "", card.get("name") or "")
            card["url"] = cards.image_url(s.room_name, card["id"])
            card["mime"] = ctype
        goal = await element_goal(s, req.goal)
        if goal:
            card["goal"] = goal
        await s.publish(cards.TOPIC, card)
        logger.info("[bridge] show room=%s kind=%s len=%d seq=%d", s.room_name, card["kind"],
                    len(blob) if blob is not None else len(card["text"]), card["seq"])
        out.update({"id": card["id"], "seq": card["seq"]})
        shown = card["id"]
    if panel is not None:
        targets = s.human_identities()
        opens = ([("board", False), ("log", False), ("cards", False), ("decisions", False)]
                 if panel == "none" else [(panel, True)])
        if targets:
            for name, on in opens:
                pkt: dict = {"panel": name, "open": on, "via": "agent"}
                if req.large and name == "cards":
                    pkt["large"] = True
                    if shown:
                        pkt["id"] = shown
                await s.publish_to(cards.UI_TOPIC, pkt, targets)
        out["panel"] = panel
        if req.large:
            out["large"] = True
    return out


class UiRequest(BaseModel):
    """UI-Befehl an die Call-Seite (uicmd.py v2); Werte prüft uicmd.normalize (422)."""
    cmd: str = Field(..., min_length=1, max_length=20)
    win: str | None = Field(None, max_length=40)
    state: str | None = Field(None, max_length=40)
    preset: str | None = Field(None, max_length=40)
    slot: str | None = Field(None, max_length=40)
    project: str | None = Field(None, max_length=40)


@router.post("/api/bridge/ui")
async def bridge_ui(req: UiRequest, s: SessionDep) -> dict:
    return await apply_ui(req, s)


async def apply_ui(req: UiRequest, s: bridge.Session) -> dict:
    """ui (REST und MCP, Produktentscheidung 19.10. abends): Fenster öffnen/schließen/minimieren/mittel/groß,
    Layout-Vorlage, Fenster in einen Slot, Fokus auf ein Projekt. Paket TOPIC_UI v2 nur an die
    Menschen im Raum; die Seite wendet es sofort an wie einen eigenen Klick. Log nur Befehl."""
    from . import uicmd  # noqa: PLC0415

    _live(s)
    s.touch()
    try:
        pkt = uicmd.packet(req.model_dump(exclude_none=True), "agent")
    except uicmd.UiError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    targets = s.human_identities()
    if targets:
        await s.publish_to(cards.UI_TOPIC, pkt, targets)
    logger.info("[bridge] ui room=%s cmd=%s humans=%d", s.room_name, pkt["cmd"], len(targets))
    applied = {k: v for k, v in pkt.items() if k not in ("v", "via")}
    return {"ok": True, "applied": applied, "humans": len(targets)}


def _card_err(e: ValueError) -> int:
    """422 für falsche Karten, 413 für zu große Dateien (klare Meldung, nie gekürzt)."""
    return 413 if re.match(r"^(pdf|csv|md) max ", str(e)) else 422   # Bilder bleiben 422 (alte Clients)


def _disposition(kind: str, name: str) -> str:
    from urllib.parse import quote  # noqa: PLC0415

    ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", name).strip() or "datei"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'


@router.get("/api/card/{room}/{cid}")
def card_image(room: str, cid: str, e: str = "", s: str = "", dl: str = "") -> Response:
    """Bild oder Datei einer Karte (show kind image, pdf, csv, md): nur mit gültiger,
    raumgebundener Signatur; sandbox-CSP und nosniff, damit ein SVG nie als Dokument Skripte
    ausführt. dl=1: als Download mit Dateinamen. Jeder Abruf zählt als "Seite hat geladen"
    (cards.FETCHES, Server-Karten in CLI-Räumen)."""
    if not _ROOM_RE.fullmatch(room) or not re.fullmatch(r"[0-9a-f]{16}", cid) or not cards.verify(room, cid, e, s):
        raise HTTPException(status_code=403, detail="forbidden")
    it = cards.IMAGES.item(room, cid)
    if it is None:
        raise HTTPException(status_code=404, detail="card image gone")
    data, ctype, name = it
    cards.FETCHES.note(cid)
    kind = next((k for k, m in cards.FILE_MIME.items() if m == ctype), "image")
    headers = {"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
               "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
    if kind == "image":
        headers["Content-Disposition"] = _disposition(kind, name or "bild") if dl == "1" else "inline"
        return Response(content=data, media_type=ctype, headers=headers)
    # Datei-Karten (Red-Team 22.10.): nie im Browser-Viewer (PDF nur über pdf.js im Canvas der
    # Call-Seite, sonst Anhang), kein Referrer mit der Signatur, kein Cache.
    headers.update({"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})
    if kind == "csv" and dl != "1":
        # Anzeige im Call holt den Originaltext: text/plain, kein .csv-Anhang, den Excel öffnet
        return Response(content=data, media_type="text/plain; charset=utf-8",
                        headers={**headers, "Content-Disposition": "inline"})
    if kind == "csv":
        data = cards.defuse_csv(data)   # Download: Formeln entschärft (CSV-1)
    headers["Content-Disposition"] = _disposition(kind, name or cards.file_name("", kind))
    return Response(content=data, media_type=ctype, headers=headers)


# ---- Bild-Karte für den direkt verbundenen CLI-Agenten (Produktentscheidung 19.10.2026) ---- #
# Die CLI per WebRTC publiziert operator.card selbst (Text, Code, Link brauchen den Server
# nicht). Ein Bild ist zu groß für den Datenkanal: die CLI legt es hier ab (Bearer = ihr
# LiveKit-Token, vh.role agent + vh.transport cli, oder der Pump-Token ihres Helfer-Hubs; keine
# neue Zugangsdaten) und bekommt id + signierte, raumgebundene URL, die sie in ihre Karte setzt.
CARD_IMAGE_PATH = "/api/card/image"
CARD_IMAGE_LIMIT = 10        # Bilder je Operator und Fenster
CARD_IMAGE_WINDOW_S = 60.0
_CARD_IMAGE_SENDS: dict[tuple[str, str], list[float]] = {}


class CardImageRequest(BaseModel):
    image: str = Field(..., min_length=1, max_length=2_000_000)   # Grenzen prüft cards.sniff_image


def _cli_operator(tok: str) -> tuple[str, str]:
    """(room, identity) des direkt verbundenen CLI-Operators zum Bearer, sonst 401/403/404/410."""
    from . import helper_hub  # noqa: PLC0415

    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <livekit token>")
    hub = helper_hub.HUBS.by_pump(tok)
    if hub is not None:
        if hub.ended:
            raise HTTPException(status_code=410, detail="session ended")
        return hub.room_name, hub.identity
    claims = verify_livekit_token(tok, api_key=os.environ.get("LIVEKIT_API_KEY", ""),
                                  api_secret=os.environ.get("LIVEKIT_API_SECRET", ""))
    if claims is None:
        raise HTTPException(status_code=404, detail="unknown or expired session")
    attrs = claims.get("attributes") if isinstance(claims.get("attributes"), dict) else {}
    room = str((claims.get("video") or {}).get("room") or "")
    ident = str(claims.get("sub") or "")
    if attrs.get("vh.role") != "agent" or attrs.get("vh.transport") != "cli" or not room or not ident:
        raise HTTPException(status_code=403, detail="not an operator token")
    if not _ROOM_RE.fullmatch(room):
        raise HTTPException(status_code=403, detail="not an operator token")
    if helper_hub._room_ended(room):
        raise HTTPException(status_code=410, detail="call has ended")
    return room, ident


def _card_image_allowed(key: tuple[str, str], now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    if len(_CARD_IMAGE_SENDS) > 1000:   # verwaiste Operatoren aufräumen
        for k in [k for k, v in _CARD_IMAGE_SENDS.items() if not v or now - v[-1] > CARD_IMAGE_WINDOW_S]:
            del _CARD_IMAGE_SENDS[k]
    sends = [t for t in _CARD_IMAGE_SENDS.get(key, []) if now - t <= CARD_IMAGE_WINDOW_S]
    if len(sends) >= CARD_IMAGE_LIMIT:
        _CARD_IMAGE_SENDS[key] = sends
        return False
    _CARD_IMAGE_SENDS[key] = [*sends, now]
    return True


CARD_BODY_MAX = 14_600_000   # größter gültiger Body (CardFileRequest.data) plus JSON


async def _card_body(request: Request, model: type[BaseModel]) -> BaseModel:
    """Body eines Karten-Uploads erst NACH der Bearer-Prüfung lesen (Red-Team ZG-2: vorher
    parste FastAPI 14 MB JSON ohne Anmeldung), mit Deckel vor und beim Lesen (413)."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > CARD_BODY_MAX:
        raise HTTPException(status_code=413, detail=f"body too large (max {CARD_BODY_MAX} bytes)")
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > CARD_BODY_MAX:
            raise HTTPException(status_code=413, detail=f"body too large (max {CARD_BODY_MAX} bytes)")
    try:
        return model.model_validate_json(bytes(buf))
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors(include_url=False, include_context=False,
                                                             include_input=False)) from None


@router.post(CARD_IMAGE_PATH)
async def card_image_upload(request: Request) -> dict:
    """Bild einer CLI-Karte ablegen -> {ok, id, url, mime}. Gleiche Grenzen und Prüfung wie
    show kind image (Magic Bytes, SVG ohne Skript 300 KB, Raster 1 MB, sonst 422), Bild nur im Speicher,
    Log nur Länge. Die Karte selbst publiziert die CLI als sie selbst (operator.card)."""
    room, ident = _cli_operator(_bearer(request))
    req = await _card_body(request, CardImageRequest)
    try:
        blob, ctype = cards.sniff_image(req.image)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if not _card_image_allowed((room, ident)):
        raise HTTPException(status_code=429, detail="too many images")
    cid = secrets.token_hex(8)
    cards.IMAGES.put(room, cid, blob, ctype)
    logger.info("[card] cli image room=%s len=%d", room, len(blob))
    return {"ok": True, "id": cid, "url": cards.image_url(room, cid), "mime": ctype}


CARD_FILE_PATH = "/api/card/file"


class CardFileRequest(BaseModel):
    """Datei einer CLI-Karte (22.10.): kind pdf, csv, md oder image, base64 mit Dateiname."""
    kind: str = Field(..., max_length=10)
    name: str | None = Field(None, max_length=400)
    data: str = Field(..., min_length=1, max_length=14_500_000)


@router.post(CARD_FILE_PATH)
async def card_file_upload(request: Request) -> dict:
    """Datei einer CLI-Karte ablegen -> {ok, id, url, mime, name, size, kind}. Gleiche Prüfung wie
    show (cards.make_card: PDF 10 MB, CSV/Markdown 2 MB UTF-8, Bild wie /api/card/image), sonst
    413/422 mit Grund. Die Karte publiziert die CLI selbst (operator.card mit url, name, size)."""
    room, ident = _cli_operator(_bearer(request))
    req = await _card_body(request, CardFileRequest)
    kind = req.kind.strip().lower()
    if kind not in ("image", *cards.FILE_KINDS):
        raise HTTPException(status_code=422, detail="kind must be image, pdf, csv or md")
    try:
        card, blob, ctype = cards.make_card(seq=0, text=None, title=None, kind=kind, data=req.data,
                                            name=req.name)
    except ValueError as e:
        raise HTTPException(status_code=_card_err(e), detail=str(e)) from None
    if not _card_image_allowed((room, ident)):
        raise HTTPException(status_code=429, detail="too many files")
    cid = card["id"]
    cards.IMAGES.put(room, cid, blob or b"", ctype or "", card.get("name") or "")
    logger.info("[card] cli file room=%s kind=%s len=%d", room, kind, len(blob or b""))
    out = {"ok": True, "id": cid, "url": cards.image_url(room, cid), "mime": ctype, "kind": kind,
           "size": len(blob or b"")}
    if card.get("name"):
        out["name"] = card["name"]
    return out


@router.post("/api/bridge/call_me")
async def bridge_call_me(req: CallMeRequest, s: SessionDep) -> dict:
    """Agent ruft den Menschen an (Teil 3/5, billing/call_me.py). Nummer nie vom Agenten."""
    return await call_me_item(req, s)


async def call_me_item(req: CallMeRequest, s: bridge.Session) -> dict:
    from .billing import call_me  # noqa: PLC0415

    _live(s)
    s.touch()
    if req.reason not in call_me.AGENT_REASONS:
        raise HTTPException(status_code=422, detail="reason must be done, blocked or decision")
    try:
        return await call_me.call_me(call_me.account_for_room(s.room_name), room=s.room_name,
                                     reason=req.reason, message=req.message, agent=s.identity)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


@router.post("/api/bridge/notify_me")
async def bridge_notify_me(req: NotifyMeRequest, s: SessionDep) -> dict:
    """SMS mit Einmal-Link an den Menschen, Anruf als Nachfass nach 10 min, höchstens einer je Tag (billing/notify_me.py)."""
    return await notify_me_item(req, s)


async def notify_me_item(req: NotifyMeRequest, s: bridge.Session) -> dict:
    from .billing import call_me, notify_me  # noqa: PLC0415

    _live(s)
    s.touch()
    if req.reason not in call_me.AGENT_REASONS:
        raise HTTPException(status_code=422, detail="reason must be done, blocked or decision")
    try:
        return await notify_me.notify_me(call_me.account_for_room(s.room_name), room=s.room_name,
                                         reason=req.reason, message=req.message)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


# ---- notify_me / call_me für den direkt verbundenen CLI-Agenten (Produktentscheidung 19.10.2026) ---- #
# Gleiche Regeln und Antworten wie die Bridge-Routen, nur ohne Bridge-Session: Raum und Operator
# kommen aus dem Bearer der CLI (_cli_operator), das Konto aus der Raumbindung.
CLI_NOTIFY_LIMIT = 5         # notify_me + call_me zusammen je Operator und Fenster
CLI_NOTIFY_WINDOW_S = 60.0
_CLI_NOTIFY_SENDS: dict[tuple[str, str], list[float]] = {}


def _cli_notify_allowed(key: tuple[str, str], now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    if len(_CLI_NOTIFY_SENDS) > 1000:   # verwaiste Operatoren aufräumen
        for k in [k for k, v in _CLI_NOTIFY_SENDS.items() if not v or now - v[-1] > CLI_NOTIFY_WINDOW_S]:
            del _CLI_NOTIFY_SENDS[k]
    sends = [t for t in _CLI_NOTIFY_SENDS.get(key, []) if now - t <= CLI_NOTIFY_WINDOW_S]
    if len(sends) >= CLI_NOTIFY_LIMIT:
        _CLI_NOTIFY_SENDS[key] = sends
        return False
    _CLI_NOTIFY_SENDS[key] = [*sends, now]
    return True


def _cli_notify_room(request: Request, reason: str) -> str:
    """Raum des CLI-Operators nach Auth, Grund- und Rate-Prüfung (401/403/404/410, 422, 429)."""
    from .billing import call_me  # noqa: PLC0415

    room, ident = _cli_operator(_bearer(request))
    if reason not in call_me.AGENT_REASONS:
        raise HTTPException(status_code=422, detail="reason must be done, blocked or decision")
    if not _cli_notify_allowed((room, ident)):
        raise HTTPException(status_code=429, detail="too many notify_me/call_me requests")
    return room


@router.post("/api/cli/notify_me")
async def cli_notify_me(req: NotifyMeRequest, request: Request) -> dict:
    """notify_me für die CLI per WebRTC: SMS mit Einmal-Link, Anruf als Nachfass (billing/notify_me.py)."""
    from .billing import call_me, notify_me  # noqa: PLC0415

    room = _cli_notify_room(request, req.reason)
    try:
        return await notify_me.notify_me(call_me.account_for_room(room), room=room,
                                         reason=req.reason, message=req.message)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


TEST_ONLY_REFUSAL = "test_only: the account of this key is not a test account; nothing was created or sent"


class AgentNotifyRequest(NotifyMeRequest):
    # Raum eines Calls, den dieses Konto selbst mit create_call angelegt hat und in dem noch niemand ist.
    room: str | None = Field(None, max_length=100)
    # Regressions-Gate (Bedingung ein Agent #1120): true = nur für ein Test-Konto (billing/notify_me.is_test_account),
    # sonst feste Ablehnung VOR jedem Anlegen oder Senden. So kann ein Tippfehler im Gate nie eine echte SMS
    # auslösen; R1 schickt es immer mit.
    test_only: bool = False


@router.post("/api/agent/notify_me")
async def agent_notify_me(req: AgentNotifyRequest, request: Request) -> dict:
    """notify_me OHNE Call für CLI-Agenten (Produktentscheidung 07.12.: "Agent arbeitet Stunden/Tage allein, braucht
    eine Entscheidung und es ist NIEMAND im Call"; seine Agenten nutzen die CLI, nicht MCP). Auth nur
    über den Agenten-Schlüssel des Kontos (Authorization: Bearer vhak_/vhdv_), kein Raum, keine
    Nummer. Der Server legt einen neuen Call an und schickt die SMS mit Einmal-Link; zurück kommen
    room und operator_invite_url für den sofortigen Join. EIN Weg mit dem MCP-Werkzeug
    (mcp_server._notify_new_call): gleiche Rechte, gleiche Regeln, gleiche feste 404.

    Mit `room` (Produktentscheidung 08.12., Raum solid-quartz-flux-XAQA: create_call, der Join wartet mit 409 auf den
    Menschen, die CLI konnte keine SMS schicken): SMS mit Einmal-Link in genau diesen Raum, ohne neuen
    Call. Derselbe Weg wie das MCP-Werkzeug notify_me mit room (mcp_server._notify_before_join): nur für
    das Konto, das den Raum angelegt hat, sonst dieselbe feste 404."""
    from . import mcp_server  # noqa: PLC0415  (mcp_server bindet dieses Modul ein)
    from .billing_routes import client_ip  # noqa: PLC0415

    if req.test_only:
        from .billing import notify_me as notify_mod  # noqa: PLC0415

        account = await asyncio.to_thread(mcp_server._caller_account, request)
        if not await asyncio.to_thread(notify_mod.is_test_account, account):
            logger.info("[notify] test_only abgelehnt: kein test-konto")
            raise HTTPException(status_code=409, detail=TEST_ONLY_REFUSAL)
    if req.room:
        return await mcp_server._notify_before_join(request, req.room, req.reason, req.message)
    return await mcp_server._notify_new_call(request, client_ip(request), req.reason, req.message)


@router.post("/api/cli/call_me")
async def cli_call_me(req: CallMeRequest, request: Request) -> dict:
    """call_me für die CLI per WebRTC: Anruf auf die bestätigte Nummer des Kontos (billing/call_me.py)."""
    from .billing import call_me  # noqa: PLC0415

    room = _cli_notify_room(request, req.reason)
    try:
        return await call_me.call_me(call_me.account_for_room(room), room=room,
                                     reason=req.reason, message=req.message,
                                     agent=_cli_operator(_bearer(request))[1])
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


@router.post("/api/bridge/decide")
async def bridge_decide(req: DecideRequest, s: SessionDep) -> dict:
    """Decision Board: Entscheidung anlegen, ändern (id + Felder, nur offen) oder löschen
    (id + delete). -> {ok, id, number}; Ergebnis später als `next`-Ereignis type decision."""
    return await decide_item(req, s)


@router.get("/api/bridge/decisions")
async def bridge_decisions(s: SessionDep) -> dict:
    """Offene Entscheidungen des Calls für den Operator, auch die der Helfer (Relay mit sender,
    MCP, Bridge): {ok, open: [{id, number, question, options, recommend, agent, from, sender?,
    state, at, age_s, mine, context?}], count, recent: [zuletzt entschiedene, gleiche Felder plus
    verdict/option/text/by, decided_age_s], boards: [Helfer-Boards {from, name, doing, open, done,
    state?, age_s, meta?}]}. Quelle ist der Worker (decisions.RPC_LIST)."""
    _live(s)
    s.touch()
    try:
        out = await s.open_decisions()
    except Exception as e:  # noqa: BLE001  RPC-Fehler/Timeout: nur die Klasse loggen
        logger.warning("[bridge] decisions rpc room=%s: %s", s.room_name, type(e).__name__)
        raise HTTPException(status_code=503, detail="voicebot did not answer, try again") from None
    if not out.get("ok"):
        raise HTTPException(status_code=int(out.get("status") or 502), detail=str(out.get("detail") or "failed"))
    rows = out.get("open") if isinstance(out.get("open"), list) else []
    # Überblick (Produktentscheidung 21.10.): zuletzt entschiedene Fragen und Helfer-Boards des Raums
    res = {"ok": True, "open": rows, "count": len(rows)}
    for k in ("recent", "boards"):
        res[k] = out.get(k) if isinstance(out.get(k), list) else []
    return res


@router.post("/api/bridge/delta")
async def bridge_delta(req: DeltaNotesRequest, s: SessionDep) -> dict:
    """Gesprächsregeln/Fakten für Delta (deltanotes.py): anlegen, listen, entfernen."""
    return await delta_notes_item(req, s)


async def delta_notes_item(req: DeltaNotesRequest, s: bridge.Session) -> dict:
    """Per RPC an den Worker (deltanotes.RPC_METHOD); nur die Session selbst (Operator), kein
    Helfer-Weg. Inhalte nie ins Log."""
    from . import deltanotes  # noqa: PLC0415

    _live(s)
    s.touch()
    body = req.model_dump(exclude_none=True)
    try:
        deltanotes.check_request(body)   # Formfehler sofort, ohne Umweg über den Worker
    except deltanotes.NotesError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    if body["op"] != "list" and not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    try:
        out = await s.delta_notes(body)
    except Exception as e:  # noqa: BLE001  RPC-Fehler/Timeout: nur die Klasse loggen
        logger.warning("[bridge] delta_notes rpc room=%s: %s", s.room_name, type(e).__name__)
        raise HTTPException(status_code=503, detail="voicebot did not answer, try again") from None
    if not out.get("ok"):
        raise HTTPException(status_code=int(out.get("status") or 502), detail=str(out.get("detail") or "failed"))
    return out


@router.post("/api/bridge/question_check")
async def bridge_question_check(req: QuestionCheckRequest, s: SessionDep) -> dict:
    """Sicherheitsnetz (question_check.py): Antwort auf ein `next`-Ereignis type question_check.
    {id, no_question: true} = die Meldung war keine Frage an den Menschen, der Server legt keinen
    Entwurf an. Eine echte Frage stellt der Agent stattdessen per decide (gilt als erledigt)."""
    return await question_check_item(req.id, req.no_question, s)


async def question_check_item(qid: str, no_question: bool, s: Any, *, sender: str | None = None) -> dict:
    """Bestätigung "keine Frage" per RPC an den Worker (question_check.RPC_CHECK). Ein CLI-Haupt-
    Agent (helper_hub.Hub) hat keine Server-Verbindung in den Raum: 409."""
    from . import question_check as qc  # noqa: PLC0415

    _live(s)
    if not no_question:
        raise HTTPException(status_code=422, detail="no_question: true, or ask the question with decide")
    rpc = getattr(s, "_worker_rpc", None)
    if not callable(rpc):
        raise HTTPException(status_code=409, detail="not available through a CLI main agent; ask with "
                                                    "decide, or the server puts it on the board itself")
    if sender is None:
        s.touch()
    body: dict = {"id": qid, "no_question": True}
    if sender is not None:
        body["sender"] = sender
    try:
        out = await rpc(qc.RPC_CHECK, body)
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge] question_check rpc room=%s: %s", s.room_name, type(e).__name__)
        raise HTTPException(status_code=503, detail="voicebot did not answer, try again") from None
    if not out.get("ok"):
        raise HTTPException(status_code=int(out.get("status") or 502), detail=str(out.get("detail") or "failed"))
    return {"ok": True, "id": qid, "no_question": True}


async def decide_item(req: DecideRequest, s: bridge.Session, *, sender: str | None = None) -> dict:
    """`sender`: Frage einer Helfer-Session über den Relay (Rate-Limit schon je Token geprüft,
    kein touch: zählt nicht als Lebenszeichen des Agenten). `no_question` allein: Bestätigung
    "keine Frage" zu einem question_check-Ereignis."""
    relay = sender is not None
    from . import decisions  # noqa: PLC0415

    if req.no_question:
        if req.question is not None or req.id or req.delete or req.options:
            raise HTTPException(status_code=422, detail="no_question: pass it alone, without question or id")
        return await question_check_item(req.no_question, True, s, sender=sender)
    _live(s)
    if not relay:
        s.touch()
    body = req.model_dump(exclude_none=True, include=set(DecideRequest.model_fields) - {"no_question"})
    if not body.get("delete"):
        body.pop("delete", None)
    if "recommend" in req.model_fields_set and req.recommend is None:
        body["recommend"] = None  # explizit null: Empfehlung entfernen
    if relay:
        body["sender"] = sender
    try:
        decisions.check_request(body)   # Formfehler sofort, ohne Umweg über den Worker
    except decisions.DecisionError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    if not relay and not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    try:
        out = await s.decide(body)
    except Exception as e:  # noqa: BLE001  RPC-Fehler/Timeout: nur die Klasse loggen
        logger.warning("[bridge] decide rpc room=%s: %s", s.room_name, type(e).__name__)
        raise HTTPException(status_code=503, detail="voicebot did not answer, try again") from None
    if not out.get("ok"):
        raise HTTPException(status_code=int(out.get("status") or 502), detail=str(out.get("detail") or "failed"))
    res = {"ok": True, "id": out.get("id"), "number": out.get("number")}
    if isinstance(out.get("rev"), int):   # Stand der Karte (Antwort-Ereignis trägt ihn wieder)
        res["rev"] = out["rev"]
    if out.get("immutable") is True:
        res["immutable"] = True
    if out.get("deleted"):
        res["deleted"] = True
        if out.get("hidden"):   # beantwortete Karte: ausgeblendet, bleibt im Verlauf (Board-Hygiene)
            res["hidden"] = True
    if out.get("merged"):     # dieselbe Frage nochmal: die offene Karte führt sie fort
        res["merged"] = True
    if isinstance(out.get("replaced"), list):   # ersetzte Abschluss-/Info-Karten (Nummern)
        res["replaced"] = [n for n in out["replaced"] if isinstance(n, int)]
    from .entrymeta import decision_missing, warnings_for  # noqa: PLC0415

    warn = warnings_for(decision_missing(body))  # Pflicht context + 3 faq (CLI 0.21.4), nie ein Fehler
    if warn:
        res["warnings"] = warn
    return res


@router.post("/api/bridge/activity")
async def bridge_activity(req: ActivityRequest, s: SessionDep) -> dict:
    """Eine Zeile `HH:MM:SS note: <text>` in den Feed der Session (Ringpuffer 15 Zeilen),
    publiziert als operator.activity höchstens alle 5 s, nur bei Änderung. Auth wie alle
    Bridge-Routen (Bearer-Session); eigenes Rate-Limit, zählt nicht als Lebenszeichen."""
    return await add_activity(req, s)


async def add_activity(req: ActivityRequest, s: bridge.Session) -> dict:
    _live(s)
    meta = _line_meta(req.context, req.faq)
    if not s.activity_allowed():
        raise HTTPException(status_code=429, detail="too many activity lines")
    goal = await element_goal(s, req.goal)
    line = await s.add_activity(req.text, meta, goal)
    if line is None:
        raise HTTPException(status_code=400, detail="empty text")
    try:
        from . import vocab as vocab_mod  # noqa: PLC0415
        acc = await asyncio.to_thread(vocab_mod.room_payer, s.room_name)
        if acc:
            await asyncio.to_thread(vocab_mod.add_auto, acc, req.text, room=s.room_name)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "type": "activity", "line": line}


RELAY_PATH = "/api/activity/relay"
RELAY_TTL_S = 12 * 3600  # Session ohne Admin-Deckel: Token-Ablauf; endet die Session früher -> 410


@router.post("/api/bridge/activity/relay-token")
async def bridge_relay_token(req: RelayTokenRequest, s: SessionDep) -> dict:
    """Activity-Relay-Token für eine Helfer-Session (Produktentscheidung 18.10.): darf NUR Feed-Zeilen an
    diese eine Session hängen. HMAC wie die Einladungen, raumgebunden, Ablauf = Lebensdauer
    der Session (ohne Deckel RELAY_TTL_S); endet die Session, ist das Token tot (410)."""
    return mint_relay(req, s)


def _relay_label(raw: str) -> str:
    from . import server as srv  # noqa: PLC0415

    try:
        label = chip.check_label(srv.clean_label(raw))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if not label or "|" in label:
        raise HTTPException(status_code=422, detail="label required (no '|')")
    return label


def _public_base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


def mint_relay(req: RelayTokenRequest, s: bridge.Session) -> dict:
    _live(s)
    label = _relay_label(req.label)
    if not s.send_allowed():
        raise HTTPException(status_code=429, detail="too many sends")
    if req.rotate:
        s.relay_rotate()
    left = s.expires_in()
    ttl = RELAY_TTL_S if left is None else min(RELAY_TTL_S, left)
    exp = int(time.time()) + ttl
    token = mint_relay_token(s.room_name, exp, s.relay_current_id(), label)
    return {"ok": True, "token": token, "url": _public_base() + RELAY_PATH, "expires_in": ttl, "label": label}


@router.post(RELAY_PATH)
async def activity_relay(req: RelayActivityRequest, request: Request) -> dict:
    """Eine Feed-Zeile von einer Helfer-Session ohne Join: Bearer = Relay-Token (nie in der
    URL). 401 ohne Token, 403 gefälscht/falscher Raum, 410 abgelaufen oder Session beendet,
    429 je Token wie activity. Inhalt wird nie geloggt."""
    if request.url.query:
        raise HTTPException(status_code=400, detail="no query parameters; token only in Authorization: Bearer")
    return await relay_activity_line(req, _bearer(request))


async def relay_activity_line(req: RelayActivityRequest, tok: str) -> dict:
    """Mit `from`: "<from>: <text>", die Seite gruppiert die Zeile dann unter diesem Helfer."""
    text = req.text
    if req.from_ is not None:
        text = f"{relay_from(req.from_)}: {text}"
    meta = _line_meta(req.context, req.faq)
    s, v, _key = relay_owner(tok)
    if req.from_ is not None:
        s.relay_saw(relay_sender(v, relay_from(req.from_)))
    line = await s.add_relay_activity(v.label, text, meta, await element_goal(s, req.goal, inherit=False))
    if line is None:
        raise HTTPException(status_code=400, detail="empty text")
    return {"ok": True, "type": "activity", "line": line}


def relay_owner(tok: str, *, limit: bool = True) -> tuple[Any, Any, str]:
    """Relay-Token prüfen -> (Besitzer, Prüfergebnis, Rate-Limit-Schlüssel). Besitzer ist die
    Bridge-/MCP-Session oder der Hub eines direkt verbundenen Agenten (helper_hub.Hub, CLI
    WebRTC). 401 ohne Token, 403 gefälscht/falscher Raum/rotiert, 410 abgelaufen oder Call
    bzw. Session beendet, 503 Haupt-Agent holt gerade nicht ab, 429 je Token
    (relay_allowed, gemeinsamer Topf aller Relay-Routen)."""
    from . import helper_hub  # noqa: PLC0415

    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <relay token>")
    v = verify_relay_token(tok)
    if not v.valid:
        if v.reason == "expired":
            raise HTTPException(status_code=410, detail="relay token expired")
        raise HTTPException(status_code=403, detail="invalid relay token")
    sessions = list(bridge.REGISTRY.sessions.values())
    s: Any = next((x for x in sessions if x.relay_owns(v.sid)), None) or helper_hub.HUBS.by_sid(v.sid)
    if s is None:
        if any(x.relay_was(v.sid) for x in sessions) or helper_hub.HUBS.revoked(v.sid):
            raise HTTPException(status_code=403, detail="relay token revoked")
        raise HTTPException(status_code=410, detail="session ended")
    if s.room_name != v.room:
        raise HTTPException(status_code=403, detail="invalid relay token")
    if s.ended:
        msg = f": {s.end_message}" if s.end_message else ""
        raise HTTPException(status_code=410, detail=f"session ended{msg}")
    if isinstance(s, helper_hub.Hub) and not s.pump_reachable():
        raise HTTPException(status_code=503, detail="main agent is not fetching helper requests "
                                                    "right now, try again shortly")
    key = tok.rsplit(".", 1)[-1]
    if limit and not s.relay_allowed(key):
        raise HTTPException(status_code=429, detail="too many activity lines")
    return s, v, key


@router.get(RELAY_PATH + "/watch")
async def activity_relay_watch(request: Request) -> dict:
    """Takt der Status-Updates des Watchers (CLI, Produktentscheidung 28.10.): 1|5|10|15 Minuten, vom Owner
    auf der Call-Seite gesetzt; null = nicht gesetzt (die CLI nimmt dann ihren Standard 15)."""
    from . import server as srv  # noqa: PLC0415
    from . import watch_interval  # noqa: PLC0415

    s, _v, _key = relay_owner(_bearer(request))
    # lang: Sprache des Calls ("en" oder "de"), die CLI formuliert die Karten-Frage danach
    return {"interval_min": watch_interval.get(s.room_name),
            "lang": "en" if srv._ROOM_LANG.get(s.room_name) == "en" else "de"}


RELAY_FROM_MAX = 40


def relay_from(v: object) -> str:
    """`from` einer Helfer-Session: 1-40 Zeichen, eine Zeile, gescrubbt wie Activity; sonst 422."""
    f = " ".join(v.split()) if isinstance(v, str) else ""
    if not f or len(f) > RELAY_FROM_MAX:
        raise HTTPException(status_code=422, detail=f"from: required, 1-{RELAY_FROM_MAX} characters "
                                                    "(name of the helper session)")
    return activity_mod.scrub(f)


def relay_sender(v: Any, frm: str) -> str:
    """Absender auf Board und Seite: "<Relay-Label>: <from>" (Label = Rechner des Tokens)."""
    return f"{v.label}: {frm}"


class RelayDecideRequest(DecideRequest):
    from_: str | None = Field(None, alias="from", max_length=400)


class RelayActivityRequest(ActivityRequest):
    from_: str | None = Field(None, alias="from", max_length=400)  # optional: Name der Helfer-Session


class RelayStatusRequest(BaseModel):
    from_: str | None = Field(None, alias="from", max_length=400)
    goal: int | str | None = None   # Ziel (goals.py): Nr oder Titel; Helfer erben nie, nur ausdrücklich
    doing: AgentText | None = Field(None, max_length=10_000)
    open: list[AgentText] | None = Field(None, max_length=200)
    done: list[AgentText] | None = Field(None, max_length=200)
    state: str | None = Field(None, max_length=20)   # arbeitet|wartet|frage|leerlauf|problem
    project: str | None = Field(None, max_length=40)  # Projekt des Helfers (projects.py, Fokus-Filter)
    # Kontext und Folgefragen je Eintrag {doing?, open?[], done?[]} (entrymeta.py, CLI 0.21.4)
    meta: dict | None = None
    # 22.10.: Anhänge des Boards [{id, name, kind}] (Karten aus relay/show, status --attach)
    attach: list | None = Field(None, max_length=20)
    # clear: Helfer-Eintrag ganz entfernen (letzter Stand, Board und Zustandspille); Standard false
    clear: bool = False


class RelayStateRequest(BaseModel):
    from_: str | None = Field(None, alias="from", max_length=400)
    state: str = Field(..., max_length=20)


def _relay_state(v: object) -> str | None:
    if v is None:
        return None
    if v not in board_mod.HELPER_STATES:
        raise HTTPException(status_code=422, detail="state must be one of " + "|".join(board_mod.HELPER_STATES))
    return str(v)


# Letztes Helfer-Board und letzter Zustand je (Raum, sub): /state ändert nur den Zustand und
# veröffentlicht dazu das zuletzt gesetzte Board, /status behält den letzten Zustand. Nur im
# Speicher, begrenzt (älteste zuerst raus); ein Neustart verliert ihn (die CLI wiederholt).
_HELPER_LAST: dict[tuple[str, str], dict] = {}
_HELPER_LAST_MAX = 2000


_HELPER_EXPIRY: dict[tuple[str, str], asyncio.TimerHandle] = {}


def _arm_helper_expiry(s: Any, sub: str, exp: int) -> None:
    """Board-Hygiene (Produktentscheidung 26.10.2026): läuft der Zugang (Relay-Token) eines Helfers ab (danach 410),
    räumt der Server sein Board und seine offenen Karten ab: operator.leave {sub} an den Worker. Jedes
    Lebenszeichen mit Token schiebt den Zeitpunkt auf das Ablaufdatum dieses Tokens."""
    key = (s.room_name, sub)
    old = _HELPER_EXPIRY.pop(key, None)
    if old is not None:
        old.cancel()
    delay = float(exp) - time.time()
    if delay <= 0:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _HELPER_EXPIRY[key] = loop.call_later(delay + 1.0, lambda: loop.create_task(_helper_gone(s, sub)))


async def _helper_gone(s: Any, sub: str) -> None:
    """Zugang des Helfers `sub` ist abgelaufen: sein Stand fällt weg (Worker räumt Board und Karten)."""
    from . import helper_hub  # noqa: PLC0415

    _HELPER_EXPIRY.pop((s.room_name, sub), None)
    _HELPER_LAST.pop((s.room_name, sub), None)
    if s.ended:   # Session weg: Teilnehmer ist raus, der Worker räumt ohnehin ab
        return
    try:
        if isinstance(s, helper_hub.Hub):
            await s.publish("operator.leave", {"sub": sub})
        else:
            await s.room.local_participant.publish_data(
                json.dumps({"sub": sub}, ensure_ascii=False).encode("utf-8"), reliable=True, topic="operator.leave")
    except Exception as e:  # noqa: BLE001
        logger.warning("[relay] helper leave room=%s: %s", s.room_name, type(e).__name__)


def _helper_last(room: str, sub: str) -> dict:
    key = (room, sub)
    d = _HELPER_LAST.pop(key, None) or {}
    _HELPER_LAST[key] = d
    while len(_HELPER_LAST) > _HELPER_LAST_MAX:
        _HELPER_LAST.pop(next(iter(_HELPER_LAST)))
    return d


@router.post(RELAY_PATH + "/decide")
async def activity_relay_decide(req: RelayDecideRequest, request: Request) -> dict:
    """Entscheidungsfrage einer Helfer-Session (Produktentscheidung 19.10.): wie /api/bridge/decide, aber mit
    Relay-Token; Absender "<Relay-Label>: <from>". Die Antwort holt die Helfer-Session mit GET
    relay/next ab. Inhalt wird nie geloggt."""
    return await relay_decide(req, _bearer(request))


async def relay_decide(req: RelayDecideRequest, tok: str) -> dict:
    frm = relay_from(req.from_)
    s, v, _key = relay_owner(tok)
    s.relay_saw(relay_sender(v, frm))
    out = await decide_item(req, s, sender=relay_sender(v, frm))
    if req.no_question:
        return out
    if out.get("deleted"):
        s.relay_forget(str(req.id or ""))
    elif out.get("id"):   # für die Kopie an den Haupt-Agenten (helper_decision)
        q = req.question if req.question is not None else req.title   # Abschlussmeldung: der Titel
        s.relay_note(str(out["id"]), v.label, frm, " ".join(q.split()) if q is not None else None)
    return out


class RelayQuestionCheckRequest(QuestionCheckRequest):
    from_: str | None = Field(None, alias="from", max_length=400)


@router.post(RELAY_PATH + "/question_check")
async def activity_relay_question_check(req: RelayQuestionCheckRequest, request: Request) -> dict:
    """Helfer-Session bestätigt "keine Frage" zu einem question_check aus ihrer relay/next-Inbox
    (Token + from wie relay/decide)."""
    frm = relay_from(req.from_)
    s, v, _key = relay_owner(_bearer(request))
    return await question_check_item(req.id, req.no_question, s, sender=relay_sender(v, frm))


@router.get(RELAY_PATH + "/status")
async def activity_relay_status_read(request: Request, from_: str | None = Query(None, alias="from")) -> dict:
    """Lesepfad für den Watcher (POST /status ersetzt das ganze Board, er muss mergen): letztes Board
    und Zustand dieser Helfer-Session aus dem Speicher; null = unbekannt. Nur der Raum des Tokens."""
    frm = relay_from(from_)
    s, v, _key = relay_owner(_bearer(request))
    d = _HELPER_LAST.get((s.room_name, relay_sender(v, frm))) or {}
    return {"board": d.get("board"), "state": d.get("state")}


@router.post(RELAY_PATH + "/status")
async def activity_relay_status(req: RelayStatusRequest, request: Request) -> dict:
    """Eigenes Status-Board einer Helfer-Session: operator.status mit sub = "<Relay-Label>:
    <from>" über die Besitzer-Session; leer (kein doing/open/done) entfernt die Karte. Das
    Haupt-Board des Agenten bleibt unberührt."""
    return await relay_status(req, _bearer(request))


async def relay_status(req: RelayStatusRequest, tok: str) -> dict:
    frm = relay_from(req.from_)
    s, v, _key = relay_owner(tok)
    _live(s)
    sub = relay_sender(v, frm)
    s.relay_saw(sub)
    if req.clear:
        # Eintrag entfernen: Stand vergessen, Paket ohne Board und ohne Zustand (boardcache wirft das
        # Helfer-Board dann raus); "state": None lässt auch die Pille auf der Seite verschwinden
        _HELPER_LAST.pop((s.room_name, sub), None)
        await _publish_helper(s, sub, {"doing": "", "open": [], "done": []}, None, clear=True, device=v.label)
        return {"ok": True}
    state = _relay_state(req.state)
    raw = {"doing": req.doing or "", "open": req.open or [], "done": req.done or []}
    if req.meta is not None:
        raw["meta"] = req.meta
    warn = status_meta_check(raw)
    b = board_mod.normalize_board(raw)
    last = _helper_last(s.room_name, sub)
    from .entrymeta import wire_board_meta  # noqa: PLC0415

    board = {k: x for k, x in (b or {"doing": "", "open": [], "done": []}).items() if k not in ("faq", "meta")}
    wire = wire_board_meta(b or {})
    if wire:  # Paketformat wie die CLI (parallel zu open/done der übernommenen Einträge)
        board["meta"] = wire
    from .projects import normalize_project  # noqa: PLC0415

    proj = normalize_project(req.project)
    if proj:
        board["project"] = proj
    goal = await element_goal(s, req.goal, inherit=False)   # Helfer erben nie, nur ausdrücklich genanntes Ziel
    if goal:
        board["goal"] = goal
    try:
        att = cards.attach_list(req.attach, s.room_name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if att:
        board["attach"] = att
    last["board"] = board
    if state:
        last["state"] = state
    _arm_helper_expiry(s, sub, v.exp)
    await _publish_helper(s, sub, board, last.get("state"), device=v.label)
    return {"ok": True, **({"warnings": warn} if warn else {})}


async def _publish_helper(s: Any, sub: str, board: dict, state: str | None, *, clear: bool = False,
                          device: str | None = None) -> None:
    """`device` (Relay-Label = Rechnername) als eigenes Feld: die Seite zeigt ihn als kleine Pille,
    ohne den Sender-Text "<Rechner>: <from>" zu zerlegen. `sub` bleibt der interne Schlüssel."""
    payload = {"sub": sub, **({"device": device} if device else {}), **board}
    if state:
        payload["state"] = state
    elif clear:
        payload["state"] = None
    try:
        await s.publish("operator.status", payload, own=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("[relay] status publish room=%s: %s", s.room_name, type(e).__name__)
        raise HTTPException(status_code=503, detail="could not publish, try again") from None


@router.post(RELAY_PATH + "/state")
async def activity_relay_state(req: RelayStateRequest, request: Request) -> dict:
    """Zustand einer Helfer-Session (arbeitet|wartet|frage|leerlauf|problem, Produktentscheidung 19.10.), von der
    CLI direkt aus den Claude-Code-Hooks gelesen: operator.status mit sub, dem zuletzt
    gesetzten Board dieser Session und `state`. Ändert nie den Inhalt des Boards."""
    return await relay_state(req, _bearer(request))


async def relay_state(req: RelayStateRequest, tok: str) -> dict:
    frm = relay_from(req.from_)
    if frm.strip().lower() == "session":
        # Fallback-Name der CLI ohne Sitzungsnamen erzeugte das leere Board "devbox: Session" (Team 06.11.)
        raise HTTPException(status_code=422, detail="from: name the helper session (not 'Session')")
    state = _relay_state(req.state)
    s, v, _key = relay_owner(tok)
    _live(s)
    sub = relay_sender(v, frm)
    s.relay_saw(sub)
    last = _helper_last(s.room_name, sub)
    last["state"] = state
    if not last.get("board"):
        # Nur Zustand merken: ein leeres Board entsteht nie aus einem Hook, erst ein echtes status setzt es
        return {"ok": True, "published": False}
    await _publish_helper(s, sub, last["board"], state, device=v.label)
    return {"ok": True}


class RelayShowRequest(BaseModel):
    """Karte einer Helfer-Session (show, Produktentscheidung 21.10.): gleiche Felder und Grenzen wie show des
    Haupt-Agenten, aber kein panel/large (Helfer steuern die Seite nicht) und Bilder nur als
    Daten (`image`), nie als URL: unbekannte Felder (url, ...) = 422."""

    model_config = {"extra": "forbid", "populate_by_name": True}
    from_: str | None = Field(None, alias="from", max_length=400)
    kind: str | None = Field(None, max_length=10)
    title: str | None = Field(None, max_length=400)
    text: str | None = Field(None, max_length=20_000)
    image: str | None = Field(None, max_length=2_000_000)   # Grenzen prüft cards.sniff_image
    # 22.10.: Datei einer Artefakt-Karte (kind pdf, csv, md, auch image) als base64 mit Dateiname
    data: str | None = Field(None, max_length=14_500_000)
    name: str | None = Field(None, max_length=400)
    context: str | None = Field(None, max_length=200_000)   # wie show: Pflicht bei kind image
    goal: int | str | None = None   # Ziel (goals.py): Nr oder Titel; Helfer erben nie, nur ausdrücklich


def lk_send_data(room: str, topic: str, payload: dict, identities: list[str] | None = None) -> bool:
    """Paket vom Server selbst an alle im Raum (LiveKit SendData, wie vocab.notify_room). Für
    Helfer-Karten in einem Raum, dessen Haupt-Agent sich per WebRTC verbindet (CLI): der Server ist
    dort kein Teilnehmer und braucht die CLI nicht mehr (22.10.: alte CLI = 503). True = zugestellt.
    `identities`: nur an diese Teilnehmer (destinationIdentities), z. B. operator.task (Kanban K3)."""
    import base64 as b64  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    from . import server as srv  # noqa: PLC0415

    api_key, api_secret = os.environ.get("LIVEKIT_API_KEY", ""), os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return False
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    body = {"room": room, "data": b64.b64encode(data).decode("ascii"), "kind": "RELIABLE", "topic": topic}
    if identities is not None:
        if not identities:
            return False   # leere Zielliste heisst niemand, nie Rundsendung (Kanban, Karte 39)
        body["destinationIdentities"] = list(identities)
    req = urllib.request.Request(
        f"{srv._lk_http_url()}/twirp/livekit.RoomService/SendData", method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {srv._lk_admin_jwt(api_key, api_secret, room)}",
                 "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[relay] send_data room=%s: %s", room, type(e).__name__)
        return False
    return True


def _room_humans(room: str) -> int | None:
    """Menschen im Raum (ListParticipants), None = nicht lesbar."""
    from . import server as srv  # noqa: PLC0415
    from .humans import is_human  # noqa: PLC0415

    parts = srv._lk_participants(room)
    if parts is None:
        return None
    return sum(1 for p in parts if is_human(p.get("identity") or "", p.get("kind"), p.get("attributes") or {}))


async def server_card(room: str, card: dict) -> dict:
    """Helfer-Karte vom Server selbst in einen CLI-Raum: SendData an alle (Seiten und Worker, der
    sie für Reloads merkt), `via: server`. Bild oder Datei: ok erst, wenn eine Seite sie über die
    signierte URL geholt hat (cards.FETCHES), sonst Grund wie ack_result."""
    pkt = {**card, "via": "server"}
    has_file = "url" in card
    if has_file:
        cards.FETCHES.expect(card["id"])
    ok = await asyncio.to_thread(lk_send_data, room, cards.TOPIC, pkt)
    if not ok:
        if has_file:
            await cards.FETCHES.wait(card["id"], timeout=0)
        return {"ok": False, "status": 503, "detail": "could not publish, try again"}
    if not has_file:
        return {"ok": True}
    n = await cards.FETCHES.wait(card["id"])
    if n:
        return {"ok": True, "shown": n}
    humans = await asyncio.to_thread(_room_humans, room)
    return cards.ack_result(set(), set(), humans if humans is not None else 1)


@router.post(RELAY_PATH + "/show")
async def activity_relay_show(req: RelayShowRequest, request: Request) -> dict:
    """Karte (Text, Code, Link, Bild) einer Helfer-Session in die Call-Seite, mit Absender
    "<Relay-Label>: <from>" auf der Karte. Prüfung wie show (cards.make_card: Magic Bytes, SVG
    ohne Skript 300 KB, Raster 1 MB), Rate-Limit wie Relay-Zeilen plus je Helfer CARD_IMAGE_LIMIT
    Bilder pro Minute. Bilder: ok erst, wenn eine Call-Seite das Bild geladen hat (vh.card_ack),
    sonst 409 mit Grund. Inhalt wird nie geloggt."""
    return await relay_show(req, _bearer(request))


async def relay_show(req: RelayShowRequest, tok: str) -> dict:
    from . import helper_hub  # noqa: PLC0415

    frm = relay_from(req.from_)
    s, v, _key = relay_owner(tok)
    _live(s)
    sender = relay_sender(v, frm)[:cards.FROM_MAX]
    s.relay_tracker().seen(sender)   # Helfer-Liveness
    try:
        card, blob, ctype = cards.make_card(seq=0, text=req.text, title=req.title, kind=req.kind,
                                            image=req.image, data=req.data, name=req.name,
                                            context=req.context, need_context=True)
    except ValueError as e:
        raise HTTPException(status_code=_card_err(e), detail=str(e)) from None
    if blob is not None and not _card_image_allowed((s.room_name, "relay|" + sender)):
        raise HTTPException(status_code=429, detail="too many images")
    card["from"] = sender
    goal = await element_goal(s, req.goal, inherit=False)
    if goal:
        card["goal"] = goal
    if blob is not None:
        cards.IMAGES.put(s.room_name, card["id"], blob, ctype or "", card.get("name") or "")
        card["url"] = cards.image_url(s.room_name, card["id"])
        card["mime"] = ctype
    logger.info("[relay] show room=%s kind=%s len=%d", s.room_name, card["kind"],
                len(blob) if blob is not None else len(card["text"]))
    if isinstance(s, helper_hub.Hub):
        # 22.10.: der Server legt die Karte selbst in den Raum und bestätigt sie selbst (vorher
        # reichte er sie an die CLI weiter, eine alte oder beschäftigte CLI gab 503)
        res = await server_card(s.room_name, card)
    else:
        s.card_seq += 1
        card["seq"] = s.card_seq
        humans = set(s.human_identities())
        if blob is not None:
            cards.ACKS.expect(card["id"])
        try:
            await s.publish(cards.TOPIC, card, own=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("[relay] show publish room=%s: %s", s.room_name, type(e).__name__)
            raise HTTPException(status_code=503, detail="could not publish, try again") from None
        res = {"ok": True}
        if blob is not None:
            loaded, failed = await cards.ACKS.wait(card["id"], humans)
            res = cards.ack_result(loaded, failed, len(humans))
    if not res.get("ok"):
        st = res.get("status")
        status = st if isinstance(st, int) and 400 <= st <= 599 else 409
        # 409 = Karte liegt im Call, aber niemand hat sie geladen: id im Header, damit status
        # --attach sie trotzdem verknüpfen kann (die Karte erscheint beim nächsten Öffnen)
        hdr = {"X-Card-Id": card["id"]} if status == 409 and "url" in card else None
        raise HTTPException(status_code=status, detail=str(res.get("detail") or res.get("error") or "not shown"),
                            headers=hdr)
    out = {"ok": True, "type": "card", "id": card["id"], "kind": card["kind"], "from": sender}
    out.update({k: res[k] for k in ("shown", "not_loaded") if k in res})
    if card.get("name"):
        out["name"] = card["name"]
    return out


@router.get(RELAY_PATH + "/next")
async def activity_relay_next(request: Request, timeout: float = 0.0) -> dict:
    """Antworten auf Fragen dieser Helfer-Session (Token + from): {events: [...]}; wartet bis
    `timeout` s (0-25), falls noch keine da ist. Kein Rate-Limit (Long-Poll)."""
    return await relay_next(request.query_params.get("from"), _bearer(request), timeout)


async def relay_next(frm_raw: object, tok: str, timeout: float) -> dict:
    frm = relay_from(frm_raw)
    s, v, _key = relay_owner(tok, limit=False)
    wait = max(0.0, min(float(timeout), 25.0))
    sender = relay_sender(v, frm)
    s.relay_saw(sender)
    events = await s.relay_take(sender, wait)
    # Karten abräumen (Produktentscheidung 29.10.2026): abgeholt = zugestellt. Bisher setzte erst ein eigenes
    # POST relay/ack `delivered`; MCP helper_next und viele CLI-Wege quittierten nie (Box-Log 29.10.:
    # 2281 relay/next, 0 relay/ack), beantwortete Helfer-Karten blieben stehen. Jetzt quittiert der
    # Server selbst, sobald die Antwort die Inbox verlassen hat (sweep_hidden blendet die Karte aus).
    ids = [str(e["id"]) for e in events if isinstance(e, dict) and e.get("type") == "decision" and e.get("id")]
    if ids:
        from . import decisions  # noqa: PLC0415

        ids = ids[:decisions.ACK_IDS_MAX]   # Helfer-Liveness (no_ack) bleibt beim eigenen relay/ack
        with contextlib.suppress(Exception):
            await s.relay_ack(sender, ids)
    return {"events": events}


class RelayAckRequest(BaseModel):
    from_: str | None = Field(None, alias="from", max_length=400)
    ids: list[str] = Field(default_factory=list, max_length=50)


@router.post(RELAY_PATH + "/ack")
async def activity_relay_ack(req: RelayAckRequest, request: Request) -> dict:
    """Zustell-Quittung einer Helfer-Session (Inhaber Karte 9): "ich (`from`) habe die Antworten
    auf diese Entscheidungen (`ids`) über relay/next bekommen". Der Server meldet es dem Worker,
    dessen Karte dann "beim Helfer angekommen" zeigt. Kein Rate-Limit (reiht sich in den Long-Poll
    ein); nur ein Anzeige-Signal, nie eine Freigabe. Inhalt wird nie geloggt."""
    from . import decisions  # noqa: PLC0415

    frm = relay_from(req.from_)
    s, v, _key = relay_owner(_bearer(request), limit=False)
    ids = [i for i in (req.ids or []) if isinstance(i, str) and i][:decisions.ACK_IDS_MAX]
    s.relay_tracker().acked(relay_sender(v, frm), ids)   # Helfer-Liveness: lebt und hat quittiert
    if ids:
        await s.relay_ack(relay_sender(v, frm), ids)
    return {"ok": True, "acked": len(ids)}


# ---- Helfer-Zugang für jeden Haupt-Agenten (Produktentscheidung 19.10.): Bridge, MCP und CLI WebRTC ---- #
HELPER_CREDENTIAL_PATH = "/api/helper/credential"
PUMP_PATH = "/api/helper/pump"


@router.post(HELPER_CREDENTIAL_PATH)
async def helper_credential(req: RelayTokenRequest, request: Request) -> dict:
    """Helfer-Zugang (Relay-Token) für den Haupt-Agenten, egal wie er verbunden ist. Bearer:
    Bridge-/MCP-Session -> wie /api/bridge/activity/relay-token; LiveKit-Token eines direkt
    verbundenen Operators (CLI WebRTC, vh.transport cli) -> Hub + Pump-Token für die CLI;
    Pump-Token -> neuer Helfer-Token desselben Hubs. rotate: true macht alle früher
    ausgegebenen Helfer-Tokens ungültig (403). Der Token gilt nur für /api/activity/relay*,
    nie für say/join, und endet mit dem Call."""
    return await mint_helper_credential(req, _bearer(request))


async def mint_helper_credential(req: RelayTokenRequest, tok: str) -> dict:
    from . import helper_hub  # noqa: PLC0415

    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <session>")
    s = bridge.REGISTRY.get(tok)
    if s is not None:
        return {**mint_relay(req, s), "transport": "mcp" if s.surface == "mcp" else "bridge"}
    hub = helper_hub.HUBS.by_pump(tok)
    pump: str | None = None
    if hub is None:
        claims = verify_livekit_token(tok, api_key=os.environ.get("LIVEKIT_API_KEY", ""),
                                      api_secret=os.environ.get("LIVEKIT_API_SECRET", ""))
        if claims is None:
            raise HTTPException(status_code=404, detail="unknown or expired session")
        attrs = claims.get("attributes") if isinstance(claims.get("attributes"), dict) else {}
        room = str((claims.get("video") or {}).get("room") or "")
        ident = str(claims.get("sub") or "")
        if attrs.get("vh.role") != "agent" or attrs.get("vh.transport") != "cli" or not room or not ident:
            raise HTTPException(status_code=403, detail="not an operator token")
        if helper_hub._room_ended(room):
            raise HTTPException(status_code=410, detail="call has ended")
        try:
            hub = helper_hub.HUBS.open(room, ident)
        except OverflowError:
            raise HTTPException(status_code=503, detail="too many helper hubs, try again later") from None
        hub.owner_agent = attrs.get("vh.owner_agent") == "1"   # signiert im Token (Kanban 10d)
        hub.owner_acct = str(attrs.get(ka.ATTR_OWNER_ACCT) or "")
        pump = ""
    if hub.ended:
        msg = f": {hub.end_message}" if hub.end_message else ""
        raise HTTPException(status_code=410, detail=f"session ended{msg}")
    label = _relay_label(req.label)
    if req.rotate:
        hub.relay_rotate()
        pump = ""   # neuer Pump-Token mit der neuen Kennung (Neuaufbau nach Neustart)
    if pump is not None:
        pump = hub.pump_token(RELAY_TTL_S)
    exp = int(time.time()) + RELAY_TTL_S
    token = mint_relay_token(hub.room_name, exp, hub.relay_current_id(), label)
    out = {"ok": True, "token": token, "url": _public_base() + RELAY_PATH, "expires_in": RELAY_TTL_S,
           "label": label, "transport": "cli"}
    if pump is not None:
        out["pump"] = {"token": pump, "url": _public_base() + PUMP_PATH}
    return out


def _hub(request: Request) -> Any:
    """Hub zum Pump-Token (Bearer); 401 ohne, 404 unbekannt, 410 beendet."""
    from . import helper_hub  # noqa: PLC0415

    tok = _bearer(request)
    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <pump token>")
    hub = helper_hub.HUBS.by_pump(tok)
    if hub is None:
        raise HTTPException(status_code=404, detail="unknown pump token")
    return hub


@router.get(PUMP_PATH)
async def helper_pump(request: Request, timeout: float = 0.0) -> dict:
    """CLI (Haupt-Agent per WebRTC) holt Helfer-Pakete ab: {items: [{kind: activity, line} |
    {kind: status, payload} | {kind: decide, id, body} | {kind: card, id, card}], ended}. Wartet
    bis `timeout` s (0-25). Die CLI publiziert sie als sie selbst; decide und card beantwortet sie
    mit pump/result."""
    from . import helper_hub  # noqa: PLC0415

    hub = _hub(request)
    if hub.ended:
        return {"items": [], "ended": True, "reason": hub.end_reason}
    wait = max(0.0, min(float(timeout), helper_hub.PUMP_WAIT_MAX_S))
    items = await hub.take(wait)
    return {"items": items, "ended": hub.ended}


class PumpResultRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    result: dict = Field(default_factory=dict)


class PumpAnswerRequest(BaseModel):
    sender: str = Field(..., min_length=1, max_length=200)
    event: dict = Field(default_factory=dict)


@router.post(PUMP_PATH + "/result")
async def helper_pump_result(req: PumpResultRequest, request: Request) -> dict:
    """Ergebnis des vh.decide-RPC, den die CLI für eine Helfer-Frage gemacht hat."""
    hub = _hub(request)
    r = req.result
    if r.get("ok") is True:   # decide: id/number/deleted; Helfer-Karte: shown/not_loaded
        res = {k: r[k] for k in ("ok", "id", "number", "deleted", "merged", "replaced", "rev", "immutable",
                                    "shown", "not_loaded") if k in r}
    else:   # Fehler des Workers oder der CLI: Status 4xx/5xx und kurze Meldung durchreichen
        st = r.get("status")
        res = {"ok": False, "status": st if isinstance(st, int) and 400 <= st <= 599 else 502,
               "detail": str(r.get("detail") or r.get("error") or "failed")[:300]}
    if not hub.resolve(req.id, res):
        raise HTTPException(status_code=404, detail="unknown request id")
    return {"ok": True}


@router.post(PUMP_PATH + "/answer")
async def helper_pump_answer(req: PumpAnswerRequest, request: Request) -> dict:
    """Antwort des Menschen auf eine Helfer-Frage (operator.decision mit sender, an die CLI
    adressiert) -> Inbox dieses Helfers für GET /api/activity/relay/next. Antwort enthält die
    Kopie für den Haupt-Agenten (helper_decision), die CLI legt sie in ihr eigenes `next`.
    Ebenso operator.question_check mit sender (question_check.py): nur in die Inbox, ohne Kopie."""
    hub = _hub(request)
    _live(hub)
    if req.sender not in hub.senders and not hub.restored:
        raise HTTPException(status_code=404, detail="unknown sender")
    if req.event.get("type") == "question_check":
        # Rückfrage des Workers zu einer Meldung dieses Helfers (question_check.py): nur in seine
        # Inbox, keine Kopie (Live-Bug 21.10.: hinter CLI WebRTC kam sie nie an, der Worker legte
        # nach 90 s eine Frage an, die der Helfer nicht kannte)
        hub.relay_inbox_put(req.sender, bridge.question_check_event(req.event))
        return {"ok": True}
    if req.event.get("type") != "decision":
        raise HTTPException(status_code=422, detail="event.type must be decision or question_check")
    ev = bridge.decision_event(req.event)
    hub.relay_inbox_put(req.sender, ev)
    # Kopie für das eigene `next` der CLI (Produktentscheidung 19.10.): sie weckt damit die Helfer-Session
    return {"ok": True, "helper_decision": hub.helper_decision_event(req.sender, ev)}


class PumpUserTurnRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=80)
    to_key: str = Field("", max_length=200)
    text: str = Field(..., min_length=1, max_length=bridge.USER_TURN_MAX)
    speaker: str = Field("", max_length=80)


@router.post(PUMP_PATH + "/user_turn")
async def helper_pump_user_turn(req: PumpUserTurnRequest, request: Request) -> dict:
    """Nutzer-Satz an einen Helfer (Produktentscheidung 21.10.): die CLI bekam das Transkript mit to_kind
    helper und to_op = sie selbst und legt den Satz hier in die Inbox dieses Helfers (relay/
    next). Nur Helfer, die über diesen Hub aktiv waren (oder to_key nach einem Neustart).
    404 unbekannter Helfer. Inhalt wird nie geloggt."""
    hub = _hub(request)
    _live(hub)
    # nach einem Neustart kennt der Hub seine aktiven Helfer noch nicht: dann gilt to_key
    payload = {"to_kind": "helper", "to": [req.to], "to_key": req.to_key if hub.restored else "",
               "to_op": hub.identity, "text": req.text, "speaker": req.speaker}
    key = hub.relay_user_turn(payload)
    if key is None:
        raise HTTPException(status_code=404, detail="unknown helper")
    return {"ok": True}


@router.post(PUMP_PATH + "/end")
async def helper_pump_end(request: Request) -> dict:
    """Haupt-Agent verlässt den Call: Hub endet, alle Helfer-Tokens antworten 410."""
    hub = _hub(request)
    hub.end_now("left", "the main agent left the call")
    return {"ok": True}


@router.post("/api/bridge/leave")
async def bridge_leave(s: SessionDep, req: LeaveRequest | None = None) -> dict:
    return await leave_session(s, req)


async def leave_session(s: bridge.Session, req: LeaveRequest | None = None) -> dict:
    if s.ended:
        return {"ok": True, **s.ended_event()}
    text = ((req.say if req else None) or "").strip()
    if text:
        with contextlib.suppress(Exception):
            await s.say(text, "append")
            await asyncio.sleep(0.5)  # let the reliable packet leave before we disconnect
    await s.end("left")
    return {"ok": True, "type": "leaving"}


@router.get("/api/bridge/info")
@router.get("/api/bridge/status")
async def bridge_status(s: SessionDep) -> dict:
    """Info zur Verbindung (peers, Operatoren, Queue). GET /api/bridge/info ist der eindeutige
    Name; GET /api/bridge/status bleibt gleich (rückwärtskompatibel). POST status = das Board."""
    return {"ok": True, "type": "status", "room": s.room_name, "identity": s.identity,
            "connected": not s.ended, "ended_reason": s.end_reason,
            **({"ended_message": s.end_message} if s.end_message else {}), "pending": len(s.events),
            "idle_s": round(s.idle_for(), 1), "idle_timeout_s": s.idle_timeout_s,
            "sse_clients": len(s.subs), "peers": s.peers(), "humans_present": s.humans_present(),
            **version.info(s.cli_version)}  # Stand Server/CLI, Update nötig? (version.py)


@router.get("/api/bridge/ledger")
async def bridge_ledger(s: SessionDep) -> dict:
    """Buchhaltung dieser Session (ledger.py, v1): letzter vollständiger Stand vom Worker (operator.ledger,
    nur kind 4). Noch keiner: v1 mit leerer Liste."""
    from . import ledger as ledger_mod  # noqa: PLC0415

    last = getattr(s, "ledger", None)
    if isinstance(last, dict):
        return {"ok": True, "type": "ledger", **last}
    return {"ok": True, "type": "ledger", "v": ledger_mod.VERSION, "ts": None, "agent": s.identity,
            "thresholds": ledger_mod.thresholds(), "items": []}


def _sse(ev: dict) -> bytes:
    return f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode()


@router.get("/api/bridge/events")
async def bridge_events(s: SessionDep) -> StreamingResponse:
    q = s.add_sub()

    async def gen():
        try:
            yield _sse({"type": "hello", "room": s.room_name, "identity": s.identity,
                        "expires_in": s.expires_in(),
                        "peers": s.peers()})
            yield _sse(s.room_state())
            if s.ended:
                yield _sse(s.ended_event())
                return
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=bridge.SSE_PING_S)
                except TimeoutError:
                    yield b": ping\n\n"
                    continue
                yield _sse(ev)
                if ev.get("type") == "ended":
                    return
        finally:
            s.remove_sub(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
