"""Konto-Kanban K3: HTTP-API (Plan docs/design/kanban-konto.md Abschnitte 17, 18, 20, 28;
verbindliches Format docs/design/kanban-schnittstellen.md Abschnitte 1 bis 3, 6).

Owner (Konto-Anmeldung wie account_routes.require_account, gleiches Ratenlimit):
  GET    /api/account/kanban?state=&agent=&marks=   {ok, states, cards, decisions_open, agents, granularity}
  GET    /api/account/kanban/{nr}                   {ok, card, events, decisions}
  PATCH  /api/account/kanban/{nr}  {state?, assignee?, title?, marks?, merge_into?, version?}
                                   verschieben, neu zuweisen, Titel, verwerfen bzw. zurückholen,
                                   zusammenlegen (Karte wird Punkt von merge_into, dann verworfen)
  POST   /api/account/kanban/{nr}/points/{idx}  {done}
  POST   /api/account/kanban/decisions/{id}/answer  {verdict, option?}   offene Entscheidung bzw.
                                   Abschluss-Karte beantworten (K5, Herkunft owner/click); läuft
                                   der Call der Frage noch: 409 invalid_transition detail in_call
  DELETE /api/account/kanban/{nr}   DELETE /api/account/kanban?agent=<key>   DELETE /api/account/kanban?all=1
  GET/PUT /api/account/kanban/granularity  {mode: order|topic}
  GET/POST /api/account/agent-keys, DELETE /api/account/agent-keys/{id}   Agenten-Schlüssel
                                   je Konto (F2 = A): Präfix vhak_, gespeichert nur der Hash,
                                   der Klartext steht genau einmal in der POST-Antwort.

Agenten (CLI): GET /api/cli/tasks?scope=, POST /api/cli/tasks/{nr}/pick|update|done|release.
  Inhaber-Aktionen eines eigenen Agenten (Produktentscheidung 06.11.: "Räum selber ab", Steuerung per Stimme):
  POST /api/cli/tasks/{nr}/move {state} | assign {assignee} | title {title} | reopen | discard
  (verworfen ist eine Markierung, keine Löschung) auf ALLEN Karten des Kontos. Nur die CLI, die
  mit dem Agenten-Schlüssel vhak_ des Raum-Kontos beigetreten ist (LiveKit-Token mit signiertem
  vh.owner_key = Konto-Tag und vh.owner_kid, Laufzeit höchstens 1 h, Entscheidung 28), solange es
  den Schlüssel noch gibt, nur im Call und nur, solange außer dem Inhaber (vh.owner=1 dieses Kontos)
  nur eigene Agenten, Delta und Mitschnitt im Raum sind; sonst 403 owner_only bzw. guest_present.
  Bridge, MCP und Einladungslinks nie (dort nur Liste und pick|update|done|release). Im Verlauf steht der Agent als Akteur (actor_kind agent, actor_via), nie als
  Owner. Helfer und Gäste nie.
  Auth: LiveKit- bzw. Pump-Token wie bridge_routes._cli_operator (im Call, Raum -> Konto), der
  Session-Token der HTTPS-Bridge bzw. MCP (`session`, eigener Agent wie beim Statusboard-Spiegel:
  agent_keys.session_owner) oder `Authorization: Bearer vhak_...` (außerhalb des Calls). Mit dem Agenten-Schlüssel nennt der
  optionale Header `X-VH-Agent` die Session (Chip-Label wie im Call), sonst gilt das Label des
  Schlüssels.
Helfer (Relay): GET RELAY_PATH/tasks?scope=&from=, POST RELAY_PATH/tasks/{nr}/...  Body mit `from`.
  Auth wie die übrigen Relay-Routen (bridge_routes.relay_owner, gemeinsames Ratenlimit je Token).

Fehler immer `{ok:false, code, error, detail?, card?}` (Schnittstelle Abschnitt 2). Änderungen
gehen in laufende Calls des Kontos per bridge_routes.lk_send_data: Topic `delta.kanban`
(upsert/delete/reset, Schnittstelle 9) NUR an Menschen mit signiertem vh.owner=1 dieses Kontos
(destinationIdentities, nie Rundsendung, nie Gäste), `operator.task` (Abschnitt 6) nur an den zuständigen
Agenten, `helper_task` in die Relay-Inbox des zuständigen Helfers. Eine Hintergrundaufgabe
markiert verwaiste Karten (kanban_store.orphan_check, Frist kanban_store.stale_s()).

Nur eigene Agenten des Konto-Inhabers (Schnittstellen 10d, agent_keys.py): CLI-Token mit dem
signierten Attribut vh.owner_agent=1 (Join mit Agenten-Schlüssel des Raum-Kontos), Helfer nur mit
Credentials eines solchen Haupt-Agenten, oder ein `vhak_`-Schlüssel des Kontos. Agenten von Gästen:
403 not_owner_agent; sie bekommen auch kein operator.task bzw. helper_task. `owner_agent` am
Actor setzt nur dieser Server.

Keine Gesprächsinhalte im Log: nur Kartennummer, Weg, Ergebnis-Code.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import agent_keys, bridge_routes, decisions, kundenlernen, style_routes, voiceauth
from . import kanban_account as ka
from . import kanban_store as ks
from .account_routes import ACCOUNT_LIMIT, ACCOUNT_WINDOW, NO_STORE, require_account

log = logging.getLogger("agent.kanban.routes")
router = APIRouter()

MAX_BODY = 16_384           # Titel/Stand bis board.ITEM_MAX, Beleg; JSON-Hülle
KEY_PREFIX = agent_keys.KEY_PREFIX
AGENT_HEADER = "x-vh-agent"
TOPIC_BROWSER = "delta.kanban"
TOPIC_TASK = "operator.task"
OPS = ("pick", "update", "done", "release")
# Inhaber-Aktionen eines eigenen Agenten im Call (Produktentscheidung 06.11., Recht: ks.RIGHTS über owner_ops)
OWNER_OPS = ("move", "assign", "reopen", "discard", "title")
SCOPES = ("mine", "assigned", "open", "all")

_AUTH_ERROR = {401: "auth_missing", 410: "session_ended", 429: "rate_limited", 503: "unavailable"}


class ApiError(Exception):
    def __init__(self, code: int, error: str, detail: str = "", card: dict | None = None) -> None:
        super().__init__(error)
        self.code, self.error, self.detail, self.card = code, error, detail, card


def _payload(code: int, error: str, detail: str = "", card: dict | None = None) -> dict:
    d: dict = {"ok": False, "code": code, "error": error}
    if detail:
        d["detail"] = detail
    if card is not None:
        d["card"] = card
    return d


def _fail(e: Exception) -> JSONResponse:
    if isinstance(e, ks.KanbanError):
        body = e.payload()
        return JSONResponse(body, status_code=e.code, headers=NO_STORE)
    if isinstance(e, ApiError):
        return JSONResponse(_payload(e.code, e.error, e.detail, e.card), status_code=e.code, headers=NO_STORE)
    assert isinstance(e, HTTPException)
    code = e.status_code
    error = _AUTH_ERROR.get(code) or ("bad_request" if code in (400, 413) else
                                      "invalid_value" if code == 422 else "auth_invalid")
    return JSONResponse(_payload(code, error, str(e.detail or "")), status_code=code, headers=NO_STORE)


def _ok(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, **data}, status_code=status, headers=NO_STORE)


async def _json(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise ApiError(413, "bad_request", "payload too large")
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        raise ApiError(400, "bad_request", "invalid json") from None
    if not isinstance(data, dict):
        raise ApiError(400, "bad_request", "object expected")
    return data


def _typed(data: dict, key: str, typ: type | tuple, *, required: bool = False) -> Any:
    v = data.get(key)
    if v is None:
        if required:
            raise ApiError(400, "bad_request", key)
        return None
    if (isinstance(v, bool) and typ is not bool) or not isinstance(v, typ):
        raise ApiError(400, "bad_request", key)
    return v


def _nr(v: str) -> int:
    """Kartennummer aus dem Pfad: ganze Zahl ab 1, sonst 422 invalid_value."""
    if not v.isdigit() or int(v) < 1:
        raise ApiError(422, "invalid_value", "nr")
    return int(v)


def _owner(request: Request) -> tuple[str, ks.Actor]:
    acc = require_account(request)
    label = "owner"
    with contextlib.suppress(Exception):
        from .billing import db  # noqa: PLC0415

        row = db.account(acc)
        if row is not None and row["display_name"]:
            label = str(row["display_name"])
    return acc, ks.Actor("owner", "owner", label, "api")


# ----- Push in laufende Calls ----------------------------------------------------------------

def _rooms(account: str) -> list[str]:
    """Laufende Räume, die das Konto angelegt hat (Inhaber = Ersteller, nie der Zahler)."""
    from . import freetier  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    try:
        return [r for r in db.active_rooms(account) if freetier.room_ended(r) is None]
    except Exception as e:  # noqa: BLE001 (Push darf nie die Antwort brechen)
        log.warning("kanban push rooms: %s", type(e).__name__)
        return []


def _send(room: str, topic: str, payload: dict, identities: list[str] | None = None) -> bool:
    """Ein Paket (Hook für Tests)."""
    return bridge_routes.lk_send_data(room, topic, payload, identities)


def _participants(room: str) -> list[dict]:
    from . import server as srv  # noqa: PLC0415

    return srv._lk_participants(room) or []


def _owner_humans(room: str, account: str, parts: list[dict] | None = None) -> list[str]:
    """Identitäten der Menschen im Raum mit signiertem vh.owner=1 DIESES Kontos (Konto-Tag). Nur
    sie bekommen delta.kanban: nie Gäste, nie ein anderes Konto, nie Rundsendung (Karte 39)."""
    out = []
    for p in _participants(room) if parts is None else parts:
        attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
        if attrs.get("vh.role") == "agent" or not p.get("identity"):
            continue
        if voiceauth.is_owner_attr(attrs) and ka.acct_matches(attrs, account):
            out.append(str(p["identity"]))
    return out


def _agent_identities(room: str, key: str, account: str) -> list[str]:
    """Teilnehmer-Identitäten des EIGENEN Agenten `key` (decisions.label_key seines Chip-Labels,
    signiertes Attribut vh.owner_agent=1)."""
    out = []
    for p in _participants(room):
        attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
        if attrs.get("vh.role") != "agent" or not agent_keys.attrs_owner(attrs, account):
            continue   # nie an Agenten von Gästen (Schnittstellen 10d)
        label = attrs.get("vh.name") or p.get("name") or p.get("identity") or ""
        if decisions.label_key(label) == key and p.get("identity"):
            out.append(str(p["identity"]))
    return out


def _relay_owners(room: str) -> list[Any]:
    from . import bridge, helper_hub  # noqa: PLC0415

    owners: list[Any] = [s for s in bridge.REGISTRY.sessions.values()
                         if s.room_name == room and not s.ended]
    owners += [h for h in helper_hub.HUBS.hubs.values() if h.room_name == room and not h.ended]
    return owners


def task_event(card: dict, ev: dict) -> dict | None:
    """operator.task bzw. helper_task (Schnittstelle 6) aus einer Verlaufszeile mit task_event."""
    name = ev.get("task_event")
    if not name:
        return None
    out: dict = {"type": "task", "event": name, "nr": card["nr"], "title": card["title"],
                 "state": card["state"], "by": ev.get("actor_label") or ev.get("actor_kind") or ""}
    if ev.get("origin"):
        out["origin"] = ev["origin"]
    if ev.get("decision"):
        out["decision"] = ev["decision"]
    if ev.get("reply"):
        out["reply"] = ev["reply"]
    return out


def _target(card: dict) -> dict | None:
    """Empfänger eines operator.task: der Pickende, sonst der Zuständige."""
    p = card.get("picked") or {}
    if p.get("by_key"):
        a = card.get("assignee") or {}
        kind = a.get("kind") if a.get("key") == p["by_key"] else ("helper" if p["by_key"].startswith("h\n")
                                                                  else "agent")
        return {"key": p["by_key"], "label": p.get("by_label") or p["by_key"], "kind": kind}
    return card.get("assignee")


def push(account: str, card: dict | None, evs: list[dict], *, actor_key: str = "",
         deleted: list[int] | None = None, reset: bool = False) -> int:
    """Stand an alle laufenden Calls des Kontos; gibt die Zahl der gesendeten Pakete zurück.
    Fehler werden ohne Inhalt geloggt und brechen nie die Antwort."""
    rooms = _rooms(account)
    sent = 0
    for room in rooms:
        try:
            if ka.account_for_room(room) != account:
                continue   # der Raum gehört (inzwischen) einem anderen Konto: nichts senden
            owners = _owner_humans(room, account)
            if reset and owners:
                cards = ks.list_cards(account, ks.Actor("owner", "owner"), "all")
                sent += _send(room, TOPIC_BROWSER, {"op": "reset", "cards": cards}, owners)
            for nr in deleted or []:
                if owners:
                    sent += _send(room, TOPIC_BROWSER, {"op": "delete", "nr": nr}, owners)
            if card is None:
                continue
            if owners:
                sent += _send(room, TOPIC_BROWSER, {"op": "upsert", "card": card}, owners)
            who = _target(card)
            for ev in evs:
                te = task_event(card, ev)
                if te is None or not who or who.get("key") == actor_key:
                    continue
                if who.get("kind") == "helper":
                    sent += _helper_put(room, who, te)
                else:
                    ids = _agent_identities(room, who["key"], account)
                    if ids:
                        sent += _send(room, TOPIC_TASK, te, ids)
        except Exception as e:  # noqa: BLE001
            log.warning("kanban push nr=%s: %s", card and card.get("nr"), type(e).__name__)
    return sent


def _helper_put(room: str, who: dict, te: dict) -> int:
    n = 0
    for s in _relay_owners(room):
        if not agent_keys.session_owner(s):
            continue   # Helfer eines Gast-Agenten bekommt nie helper_task (Schnittstellen 10d)
        key = s.relay_helper_key(str(who.get("label") or ""))
        if key:
            s.relay_inbox_put(key, {**te, "type": "helper_task", "ts": time.time()})
            n += 1
    return n


async def _push_async(*a: Any, **k: Any) -> None:
    try:
        await asyncio.to_thread(push, *a, **k)
    except Exception as e:  # noqa: BLE001
        log.warning("kanban push: %s", type(e).__name__)


# ----- Owner-Routen --------------------------------------------------------------------------

def _decisions_open(account: str) -> list[dict]:
    with ks._ro() as c:
        nr_of = {r["id"]: r["nr"] for r in c.execute("SELECT id, nr FROM kanban_card WHERE account = ?",
                                                      (account,))}
        rows = c.execute("SELECT * FROM kanban_decision WHERE account = ? AND state IN ('open', 'unseen')"
                         " ORDER BY created, decision_id", (account,)).fetchall()
    live = set(_rooms(account)) if rows else set()
    out = []
    for r in rows:
        d = ks._dec_dict(r) or {}
        out.append({"id": d["decision_id"], "number": d["number"], "card_type": d["card_type"],
                    "state": d["state"], "question": d["question"] or "", "options": d["options"] or [],
                    "card": nr_of.get(d["card_id"]), "created": d["created"],
                    "asked_by": d["asked_by"] or "", "summary": d["summary"] or "",
                    "evidence": d["evidence"] or [], "live": bool(d["live"]),
                    "in_call": bool(d["room"]) and d["room"] in live, "goal": d.get("goal")})
    return out


def _card_filter(cards: list[dict], state: str | None, agent: str | None, marks: str | None) -> list[dict]:
    want = [m for m in (marks or "").split(",") if m]
    akey = decisions.label_key(agent) if agent else None
    out = []
    for c in cards:
        if state and c["state"] != state:
            continue
        if agent:
            keys = {(c.get("assignee") or {}).get("key"), (c.get("picked") or {}).get("by_key")}
            if agent not in keys and akey not in keys:
                continue
        if any(m not in c["marks"] for m in want):
            continue
        out.append(c)
    return out


@router.get("/api/account/kanban")
async def kanban_list(request: Request, state: str | None = None, agent: str | None = None,
                      marks: str | None = None) -> JSONResponse:
    try:
        acc, me = _owner(request)
        for m in (marks or "").split(","):
            if m and m not in ks.MARKS:
                raise ApiError(422, "invalid_value", "marks")
        sts = await asyncio.to_thread(ks.states)
        if state and state not in {s["key"] for s in sts}:
            raise ApiError(422, "invalid_value", "state")
        cards = await asyncio.to_thread(ks.list_cards, acc, me, "all")
        return _ok({"states": sts, "cards": _card_filter(cards, state, agent, marks),
                    "decisions_open": await asyncio.to_thread(_decisions_open, acc),
                    "agents": await asyncio.to_thread(ks.known_agents, acc),
                    "granularity": await asyncio.to_thread(ks.granularity, acc)})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.get("/api/account/kanban/granularity")
async def kanban_granularity(request: Request) -> JSONResponse:
    try:
        acc, _me = _owner(request)
        return _ok({"mode": await asyncio.to_thread(ks.granularity, acc), "modes": list(ks.GRANULARITIES)})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.put("/api/account/kanban/granularity")
async def kanban_granularity_put(request: Request) -> JSONResponse:
    try:
        acc, _me = _owner(request)
        mode = _typed(await _json(request), "mode", str, required=True)
        await asyncio.to_thread(ks.set_granularity, acc, mode)
        return _ok({"mode": mode, "modes": list(ks.GRANULARITIES)})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


VERDICTS_ANSWER = ("yes", "no", "option", "seen")


def _answer_item(d: dict, data: dict, me: ks.Actor) -> dict:
    """Antwort der Kontoseite (K5) auf eine offene Entscheidung bzw. Abschluss-Karte prüfen:
    Abschluss-Karte nur `seen`; mit Optionen nur `option` mit gültigem Index; ohne Optionen
    `yes`/`no`. Eigene Antwort (`other`) bleibt der Sprache im Call vorbehalten (decisions.py)."""
    verdict = _typed(data, "verdict", str, required=True)
    option = _typed(data, "option", int)
    if verdict not in VERDICTS_ANSWER:
        raise ApiError(422, "invalid_value", "verdict")
    opts = d.get("options") or []
    if d.get("card_type") == "done":
        if verdict != "seen":
            raise ApiError(422, "invalid_value", "verdict")
    elif opts:
        if verdict != "option" or option is None or not 0 <= option < len(opts):
            raise ApiError(422, "invalid_value", "option")
    elif verdict not in ("yes", "no"):
        raise ApiError(422, "invalid_value", "verdict")
    return {"id": d["decision_id"], "card_type": d.get("card_type") or "decision", "verdict": verdict,
            "option": option if verdict == "option" else None, "answered_by": "owner",
            "answered_via": "click", "answered_by_label": me.label, "answered_role": "owner",
            "decided_at": time.time()}


def _answer(acc: str, did: str, data: dict, me: ks.Actor) -> tuple[dict, list[dict], list[dict]]:
    d = ks.get_decision(acc, did)
    if d is None:
        raise ApiError(404, "unknown_decision")
    if d["state"] not in ("open", "unseen"):
        raise ApiError(409, "invalid_transition", "decided")
    if d.get("room") and d["room"] in _rooms(acc):
        # Läuft der Call noch, liegt die Frage auf dessen Entscheidungsboard: dort beantworten,
        # damit Board, Anleger und Konto nicht auseinanderlaufen.
        raise ApiError(409, "invalid_transition", "in_call")
    evs = ks.on_decision(acc, d.get("room"), _answer_item(d, data, me), "decided", owner_agent=True)
    nrs = sorted({e["nr"] for e in evs if e.get("nr")})
    cards = []
    for nr in nrs:
        with contextlib.suppress(ks.KanbanError):
            cards.append(ks.get_card(acc, nr))
    return ks.get_decision(acc, did) or d, evs, cards


@router.post("/api/account/kanban/decisions/{did}/answer")
async def kanban_decision_answer(did: str, request: Request) -> JSONResponse:
    """Offene Entscheidung bzw. Abschluss-Karte auf der Kontoseite beantworten (Plan Abschnitt 14,
    18, 22): Herkunft owner/click; Wirkung auf Karten über kanban_store.on_decision."""
    try:
        acc, me = _owner(request)
        data = await _json(request)
        d, evs, cards = await asyncio.to_thread(_answer, acc, did, data, me)
        for card in cards:
            await _push_async(acc, card, [e for e in evs if e.get("nr") == card["nr"]], actor_key=me.key)
        log.info("kanban owner answer type=%s cards=%s", d.get("card_type"), len(cards))
        return _ok({"decision": {"id": d["decision_id"], "number": d["number"], "state": d["state"],
                                 "verdict": d.get("verdict"), "option": d.get("option")},
                    "cards": cards})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


def _decisions_of(account: str, nr: int) -> list[dict]:
    with ks._ro() as c:
        card = ks._load(c, account, nr)
        return [ks._dec_dict(r) for r in ks._decs(c, account, card["id"])]


@router.get("/api/account/kanban/{nr_raw}")
async def kanban_card(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        acc, _me = _owner(request)
        card = await asyncio.to_thread(ks.get_card, acc, nr)
        return _ok({"card": card, "events": await asyncio.to_thread(ks.events, acc, nr),
                    "decisions": await asyncio.to_thread(_decisions_of, acc, nr)})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


def _assignee_arg(v: Any) -> dict | None:
    """Zuständiger aus der Kontoseite: {key, label, kind} oder ein Chip-Label (Agent)."""
    if v is None:
        return None
    if isinstance(v, str):
        label = " ".join(v.split())
        if not label:
            raise ApiError(422, "invalid_value", "assignee")
        return {"key": decisions.label_key(label), "label": label, "kind": "agent"}
    if isinstance(v, dict) and isinstance(v.get("key"), str) and v["key"]:
        kind = v.get("kind") or "agent"
        if kind not in ("agent", "helper"):
            raise ApiError(422, "invalid_value", "assignee")
        key = v["key"] if kind == "helper" else decisions.label_key(v["key"])
        return {"key": key, "label": str(v.get("label") or v["key"]), "kind": kind}
    raise ApiError(400, "bad_request", "assignee")


def _patch_events(card: dict, data: dict) -> list[dict]:
    evs: list[dict] = []
    title = _typed(data, "title", str)
    if title is not None:
        evs.append({"type": "title", "title": title})
    if "assignee" in data:
        evs.append({"type": "assign", "assignee": _assignee_arg(data["assignee"])})
    marks = _typed(data, "marks", list)
    if marks is not None:
        if any(not isinstance(m, str) for m in marks):
            raise ApiError(400, "bad_request", "marks")
        if "verworfen" in marks and "verworfen" not in card["marks"]:
            evs.append({"type": "discard"})
        elif "verworfen" not in marks and "verworfen" in card["marks"]:
            evs.append({"type": "reopen"})
    state = _typed(data, "state", str)
    if state is not None:
        evs.append({"type": "move", "state": state})
    into = _typed(data, "merge_into", int)
    if into is not None:
        evs.append({"type": "merge", "into": into})
    if not evs:
        raise ApiError(400, "bad_request", "state, assignee, title, marks or merge_into")
    return evs


def _apply_all(acc: str, nr: int, evs: list[dict], me: ks.Actor, version: int | None) -> tuple[dict, list]:
    out_evs: list = []
    card = ks.get_card(acc, nr)
    for i, ev in enumerate(evs):
        if i == 0 and version is not None:
            ev = {**ev, "version": version}
        card, got = ks.transition(acc, nr, ev, me)
        out_evs += got
    return card, out_evs


@router.patch("/api/account/kanban/{nr_raw}")
async def kanban_patch(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        acc, me = _owner(request)
        data = await _json(request)
        version = _typed(data, "version", int)
        current = await asyncio.to_thread(ks.get_card, acc, nr)
        evs = _patch_events(current, data)
        card, got = await asyncio.to_thread(_apply_all, acc, nr, evs, me, version)
        log.info("kanban owner patch nr=%s ops=%s", nr, ",".join(e["type"] for e in evs))
        await _push_async(acc, card, got, actor_key=me.key)
        into = next((e["into"] for e in evs if e["type"] == "merge"), None)
        if into is not None:   # Zielkarte hat einen neuen Punkt: auch sie in laufende Calls
            await _push_async(acc, await asyncio.to_thread(ks.get_card, acc, into), [], actor_key=me.key)
        return _ok({"card": card})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post("/api/account/kanban/{nr_raw}/points/{idx_raw}")
async def kanban_point(nr_raw: str, idx_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        idx = int(idx_raw) if idx_raw.isdigit() else -1
        acc, me = _owner(request)
        data = await _json(request)
        done = _typed(data, "done", bool, required=True)
        card, got = await asyncio.to_thread(
            ks.transition, acc, nr, {"type": "update", "point": idx, "point_done": done,
                                     "version": _typed(data, "version", int)}, me)
        await _push_async(acc, card, got, actor_key=me.key)
        return _ok({"card": card})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.delete("/api/account/kanban/{nr_raw}")
async def kanban_delete(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        acc, _me = _owner(request)
        await asyncio.to_thread(ks.delete_card, acc, nr)
        await _push_async(acc, None, [], deleted=[nr])
        return _ok({"deleted": [nr]})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


def _delete_agent(acc: str, key: str) -> list[int]:
    keys = {key, decisions.label_key(key)}
    nrs = [c["nr"] for c in ks.list_cards(acc, ks.Actor("owner", "owner"), "all")
           if (c.get("assignee") or {}).get("key") in keys]
    for nr in nrs:
        ks.delete_card(acc, nr)
    return nrs


def _delete_all(acc: str) -> list[int]:
    """Alles des Kontos hart löschen: Karten samt Verlauf und Wortlaut, Entscheidungen im Konto,
    offene Rückfragen, bekannte Agenten. Der Nummernzähler bleibt (Nummern nie wiederverwendet)."""
    nrs = [c["nr"] for c in ks.list_cards(acc, ks.Actor("owner", "owner"), "all")]
    for nr in nrs:
        ks.delete_card(acc, nr)
    with ks._tx() as c:
        for t in ("kanban_decision", "kanban_pending", "kanban_dup_ok", "kanban_agent", "kanban_goal"):
            c.execute(f"DELETE FROM {t} WHERE account = ?", (acc,))  # noqa: S608 (feste Namen)
    return nrs


@router.delete("/api/account/kanban")
async def kanban_delete_many(request: Request, agent: str | None = None, all: str | None = None) -> JSONResponse:  # noqa: A002
    """Alle Karten eines Agenten (`agent=<key>`) oder alles (`all=1`); ohne beides 400."""
    try:
        acc, _me = _owner(request)
        if all == "1" and not agent:
            nrs = await asyncio.to_thread(_delete_all, acc)
            await _push_async(acc, None, [], reset=True)
        elif agent and all is None:
            nrs = await asyncio.to_thread(_delete_agent, acc, agent)
            await _push_async(acc, None, [], deleted=nrs)
        else:
            raise ApiError(400, "bad_request", "agent=<key> or all=1")
        log.info("kanban owner delete count=%s", len(nrs))
        return _ok({"deleted": nrs})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


# ----- Agenten-Schlüssel je Konto (F2 = A) ---------------------------------------------------

@router.get("/api/account/agent-keys")
async def agent_keys_list(request: Request) -> JSONResponse:
    try:
        acc, _me = _owner(request)
        # Kunden brauchen keinen Schlüssel (Produktentscheidung 28.10.: Rechte kommen vom Call-Inhaber, "ow"-
        # Einladung). Die Kontoseite zeigt den Abschnitt nur Entwickler-/internen Konten
        # (freetier.account_exempt, dieselbe Liste wie Gratis-Ausnahme und Funnel "intern").
        from . import freetier  # noqa: PLC0415

        dev = await asyncio.to_thread(freetier.account_exempt, acc)
        return _ok({"keys": await asyncio.to_thread(agent_keys.list_keys, acc), "developer": bool(dev)})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post("/api/account/agent-keys")
async def agent_keys_create(request: Request) -> JSONResponse:
    try:
        acc, _me = _owner(request)
        raw = _typed(await _json(request), "label", str, required=True)
        label = bridge_routes._relay_label(raw)   # wie Chip-Labels: sauber, Länge, ohne '|'
        view, token = await asyncio.to_thread(agent_keys.create, acc, label)
        kundenlernen.capture(acc, "agent_key_created")
        return _ok({"key": view, "token": token}, status=201)
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.delete("/api/account/agent-keys/{kid}")
async def agent_keys_delete(kid: str, request: Request) -> JSONResponse:
    try:
        acc, _me = _owner(request)
        if not await asyncio.to_thread(agent_keys.delete, acc, kid):
            raise ApiError(404, "unknown_key")
        return _ok({"deleted": kid})
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


# ----- Agenten und Helfer: task list / pick / update / done / release ------------------------

def _claims(tok: str) -> dict | None:
    import os  # noqa: PLC0415

    return bridge_routes.verify_livekit_token(tok, api_key=os.environ.get("LIVEKIT_API_KEY", ""),
                                              api_secret=os.environ.get("LIVEKIT_API_SECRET", ""))


def _cli_label(claims: dict | None, room: str, ident: str) -> str:
    """Chip-Label des CLI-Operators: vh.name aus dem LiveKit-Token; beim Pump-Token aus der
    Teilnehmerliste des Raums; sonst die Identität."""
    if claims:
        attrs = claims.get("attributes") if isinstance(claims.get("attributes"), dict) else {}
        return str(attrs.get("vh.name") or claims.get("name") or ident)
    for p in _participants(room):
        if p.get("identity") == ident:
            attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
            return str(attrs.get("vh.name") or p.get("name") or ident)
    return ident


def _cli_owner_agent(tok: str, claims: dict | None, room: str, ident: str, account: str) -> bool:
    """Eigener Agent des Inhabers? LiveKit-Token: signiertes Attribut vh.owner_agent; Pump-Token:
    Flag des Hubs (aus dem Token beim Öffnen), sonst die Teilnehmerliste (agent_keys.session_owner)."""
    if claims is not None:
        return agent_keys.attrs_owner(claims.get("attributes"), account)
    from . import helper_hub  # noqa: PLC0415

    hub = helper_hub.HUBS.by_pump(tok)
    return hub is not None and agent_keys.session_owner(hub)


def _agent_label_header(request: Request, default: str) -> str:
    raw = request.headers.get(AGENT_HEADER)
    if raw is None:
        return default
    return bridge_routes._relay_label(raw)


def _not_owner(via: str) -> ApiError:
    log.info("kanban rejected not_owner_agent via=%s", via)
    return ApiError(403, "not_owner_agent")


def _bridge_agent(tok: str) -> tuple[str, str, str] | None:
    """Bridge-/MCP-Session zum Bearer -> (Konto, Raum, Label), sonst None (anderer Token-Typ).
    Eigener Agent wie beim Statusboard-Spiegel: agent_keys.session_owner (serverseitiges Flag aus
    dem Join plus Konto-Tag, nach Neustart das signierte Teilnehmer-Attribut), sonst 403."""
    from . import bridge  # noqa: PLC0415

    s = bridge.REGISTRY.get(tok)
    if s is None:
        return None
    if s.ended:
        raise ApiError(410, "session_ended")
    acc = ka.account_for_room(s.room_name)
    if not acc:
        raise ApiError(404, "no_account")
    if not agent_keys.session_owner(s):
        raise _not_owner("bridge")
    label = _cli_label(None, s.room_name, s.identity)
    return acc, s.room_name, (s.label or label) if label == s.identity else label


def _cli_actor(request: Request) -> tuple[str, ks.Actor, str | None]:
    """(Konto, Actor, Raum) für /api/cli/tasks*: Agenten-Schlüssel, Call-Token oder Bridge-/MCP-
    Session (Liste und pick|update|done|release). Nur eigene Agenten des Inhabers (Schnittstellen
    10d), sonst 403 not_owner_agent. Inhaber-Aktionen: _owner_actor."""
    acc, label, room, _via, _kid = _resolve(request)
    return _agent_actor(acc, label, room)


def _resolve(request: Request) -> tuple[str, str, str | None, str, str | None]:
    """Bearer -> (Konto, Label, Raum, Bearer-Typ, Schlüssel-Kennung). Die Kennung gibt es nur
    für den LiveKit-Token einer CLI, die mit dem vhak_-Schlüssel des Raum-Kontos beigetreten ist
    (signiert: vh.owner_key == Konto-Tag des Raum-Kontos, vh.owner_kid), sonst None."""
    tok = bridge_routes._bearer(request)
    if not tok:
        raise ApiError(401, "auth_missing")
    br = None if agent_keys.is_key(tok) else _bridge_agent(tok)
    via, kid = "bridge", None
    if br is not None:
        acc, room, label = br
    elif agent_keys.is_key(tok):   # vhak_ oder Rechner vhdv_ (Geräte-Login)
        via = "key"
        hit = agent_keys.lookup(tok)
        if hit is None:
            raise ApiError(401, "auth_invalid", "unknown agent key")
        acc, key_label = hit
        label = _agent_label_header(request, key_label)
        room = None
    else:
        room, ident = bridge_routes._cli_operator(tok)
        acc = ka.account_for_room(room)
        if not acc:
            raise ApiError(404, "no_account")
        claims = _claims(tok)
        if not _cli_owner_agent(tok, claims, room, ident, acc):
            raise _not_owner("cli")
        label = _cli_label(claims, room, ident)
        via = "livekit" if claims is not None else "pump"
        attrs = claims.get("attributes") if claims and isinstance(claims.get("attributes"), dict) else {}
        if attrs.get(ka.ATTR_OWNER_KEY) == ka.tag(acc) and attrs.get(ka.ATTR_OWNER_KID):
            kid = str(attrs[ka.ATTR_OWNER_KID])   # signiert: CLI-Join mit vhak_ genau des Raum-Kontos
    return acc, label, room, via, kid


def _owner_alone(room: str | None, acc: str) -> bool:
    """Inhaber-Aktionen eines Agenten: nur im Call, mit dem Inhaber (vh.owner=1 dieses Kontos) im
    Raum und sonst NUR eigenen Agenten dieses Kontos (signiertes vh.owner_agent mit passendem
    Konto-Tag), Delta/Worker (LiveKit kind AGENT) und Mitschnitt/Egress. Jeder andere Teilnehmer,
    auch ein Gast-Agent oder ein Mensch, der als Agent beitrat, sperrt: 403 guest_present (der
    Agent hört alle im Call, Review 06.11.). Inhaber fehlt oder Liste nicht lesbar: False
    (403 owner_only). Blockiert (LiveKit-Abfrage): nur über asyncio.to_thread aufrufen."""
    from . import humans  # noqa: PLC0415

    if room is None:
        return False
    parts = _participants(room)
    owners = set(_owner_humans(room, acc, parts))
    for p in parts:
        ident = str(p.get("identity") or "")
        attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
        if ident in owners or humans.is_system_kind(p.get("kind")) or humans.is_recorder(ident):
            continue
        if p.get("kind") in (2, "EGRESS"):   # Egress-Dienst (Aufnahme), kein Zuhörer im Call
            continue
        if attrs.get("vh.role") == "agent" and agent_keys.attrs_owner(attrs, acc):
            continue
        log.info("kanban rejected guest_present")
        raise ApiError(403, "guest_present")
    return bool(owners)


def _agent_actor(acc: str, label: str, room: str | None) -> tuple[str, ks.Actor, str | None]:
    a = ks.Actor("agent", decisions.label_key(label), label, "cli", owner_agent=True)
    if not style_routes._rate_ok(f"kanban:{acc}:{a.key}", ACCOUNT_LIMIT, ACCOUNT_WINDOW):
        raise ApiError(429, "rate_limited")
    return acc, a, room


async def _owner_actor(request: Request) -> tuple[str, ks.Actor, str | None]:
    """Actor für Inhaber-Aktionen (Inhaber, Entscheidung 28: "nur via cli inkl schlüssel"):
    owner_ops NUR für den LiveKit-Token einer CLI mit dem vhak_-Schlüssel des Raum-Kontos, solange
    es den Schlüssel noch gibt (Widerruf wirkt sofort) und der Inhaber allein mit eigenen Agenten
    im Raum ist. Bridge, MCP, Pump-Token, Schlüssel ohne Call, ow-/ac-Einladungen: owner_ops False,
    die Prüfstelle antwortet 403 owner_only. Ratenlimit je Konto VOR der LiveKit-Abfrage.
    `via` (Bearer-Typ) steht in Log und Verlauf (actor_via)."""
    acc, label, room, via, kid = _resolve(request)
    acc, a, room = _agent_actor(acc, label, room)
    if kid is None or room is None:
        return acc, a, room
    if not style_routes._rate_ok(f"kanban-owner-ops:{acc}", ACCOUNT_LIMIT, ACCOUNT_WINDOW):
        raise ApiError(429, "rate_limited")
    if not await asyncio.to_thread(agent_keys.key_alive, kid, acc):
        log.info("kanban rejected owner_ops key_revoked")
        return acc, a, room
    if not await asyncio.to_thread(_owner_alone, room, acc):
        return acc, a, room
    return acc, dataclasses.replace(a, via=via, owner_ops=True), room


def _session_actor(tok: str) -> tuple[str, ks.Actor, str | None]:
    """Wie _cli_actor, nur für den `session`-Handle eines MCP-Tools (Bridge-Session); nie
    Inhaber-Aktionen."""
    br = _bridge_agent(tok) if tok and not agent_keys.is_key(tok) else None
    if br is None:
        raise ApiError(404, "unknown_session", "unknown or expired bridge session")
    acc, room, label = br
    return _agent_actor(acc, label, room)


def _http(e: Exception) -> HTTPException:
    """Kanban-Fehler als HTTPException für die MCP-Tools ("<code>: <error>[ <detail>]")."""
    if isinstance(e, HTTPException):
        return e
    detail = f"{e.error} {e.detail}".strip() if e.detail else e.error   # type: ignore[attr-defined]
    return HTTPException(status_code=e.code, detail=detail)   # type: ignore[attr-defined]


async def mcp_tasks(tok: str, scope: str = "mine") -> dict:
    """MCP-Tool `tasks`: Karten wie GET /api/cli/tasks (eigener Agent, Bridge-Session)."""
    try:
        acc, a, room = _session_actor(tok)
        return {"ok": True, **await asyncio.to_thread(_do_list, acc, a, scope, room)}
    except (ks.KanbanError, ApiError) as e:
        raise _http(e) from None


async def mcp_task(tok: str, nr: int, op: str, data: dict) -> dict:
    """MCP-Tool `task`: eine Aktion wie POST /api/cli/tasks/{nr}/{op}."""
    try:
        if not isinstance(nr, int) or isinstance(nr, bool) or nr < 1:
            raise ApiError(422, "invalid_value", "nr")
        if op in OWNER_OPS:
            raise ApiError(403, "owner_only")   # MCP nie (Entscheidung 28)
        acc, a, room = _session_actor(tok)
        return json.loads((await _run_op(acc, a, room, nr, op, data)).body)
    except (ks.KanbanError, ApiError) as e:
        raise _http(e) from None


def _relay_actor(request: Request, frm_raw: object) -> tuple[str, ks.Actor, str]:
    """Helfer über Relay: nur mit Credentials, die ein eigener Agent des Inhabers ausgestellt hat."""
    tok = bridge_routes._bearer(request)
    if not tok:
        raise ApiError(401, "auth_missing")
    frm = bridge_routes.relay_from(frm_raw)
    s, v, _key = bridge_routes.relay_owner(tok)
    acc = ka.account_for_room(s.room_name)
    if not acc:
        raise ApiError(404, "no_account")
    if not agent_keys.session_owner(s):
        raise _not_owner("relay")
    sender = bridge_routes.relay_sender(v, frm)
    s.relay_saw(sender)
    return acc, ks.Actor("helper", ka.helper_key(sender), frm, "relay", owner_agent=True), s.room_name


def _states_short() -> list[dict]:
    return [{"key": s["key"], "label": s["label"], "group": s["group"]} for s in ks.states()]


def _do_list(acc: str, a: ks.Actor, scope: str, room: str | None) -> dict:
    if scope not in SCOPES:
        raise ApiError(422, "invalid_value", "scope")
    ks.seen(acc, a.key, a.label, a.who()["kind"], room, owner_agent=a.owner_agent)
    return {"states": _states_short(), "cards": ks.list_cards(acc, a, scope)}


def _owner_op_event(op: str, data: dict) -> dict:
    """Inhaber-Aktion eines eigenen Agenten: move {state}, assign {assignee}, title {title},
    reopen, discard (Markierung verworfen, nie physisch löschen)."""
    ev: dict = {"type": op}
    if op == "move":
        ev["state"] = _typed(data, "state", str, required=True)
    elif op == "title":
        ev["title"] = _typed(data, "title", str, required=True)
    elif op == "assign":
        if "assignee" not in data:
            raise ApiError(400, "bad_request", "assignee")
        ev["assignee"] = _assignee_arg(data["assignee"])
    v = _typed(data, "version", int)
    if v is not None:
        ev["version"] = v
    return ev


def _op_event(op: str, data: dict) -> dict:
    if op in OWNER_OPS:
        return _owner_op_event(op, data)
    ev: dict = {"type": op}
    note = _typed(data, "note", str)
    if note is not None:
        ev["note"] = note
    if op in ("pick", "update"):
        eta = _typed(data, "eta", str)
        if eta is not None:
            ev["eta"] = eta
    if op == "update":
        if note is None and data.get("eta") is None and data.get("point") is None:
            raise ApiError(400, "bad_request", "note")
        for k, typ in (("point", int), ("point_done", bool), ("version", int)):
            v = _typed(data, k, typ)
            if v is not None:
                ev[k] = v
    if op == "done":
        proof = data.get("proof")
        if proof is None or proof == "":
            raise ApiError(400, "bad_request", "proof required")
        if not isinstance(proof, str):
            raise ApiError(400, "bad_request", "proof")
        ev["proof"] = proof
        point = _typed(data, "point", int)
        if point is not None:
            ev["point"] = point
    return ev


async def _run_op(acc: str, a: ks.Actor, room: str | None, nr: int, op: str, data: dict) -> JSONResponse:
    if op not in OPS + OWNER_OPS:
        raise ApiError(400, "bad_request", "op must be pick, update, done, release, move, assign, reopen, "
                                           "discard or title")
    ev = _op_event(op, data)
    card, got = await asyncio.to_thread(ks.transition, acc, nr, ev, a, room=room)
    log.info("kanban %s nr=%s via=%s owner_ops=%s", op, nr, a.via, a.owner_ops)
    await _push_async(acc, card, got, actor_key=a.key)
    return _ok({"card": card})


@router.get("/api/cli/tasks")
async def cli_tasks(request: Request, scope: str = "mine") -> JSONResponse:
    try:
        acc, a, room = _cli_actor(request)
        return _ok(await asyncio.to_thread(_do_list, acc, a, scope, room))
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post("/api/cli/tasks/{nr_raw}/{op}")
async def cli_task_op(nr_raw: str, op: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        acc, a, room = await _owner_actor(request) if op in OWNER_OPS else _cli_actor(request)
        return await _run_op(acc, a, room, nr, op, await _json(request))
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


# ----- Wächter und Helfer: Karte mit Wortlaut, Unterpunkt, Entscheidung verknüpfen -----------
# Muss VOR den generischen /tasks/{nr}/{op}-Routen stehen (sonst fängt {op} "points" und "link" ab).

def _do_create(acc: str, a: ks.Actor, data: dict) -> tuple[dict, list[dict]]:
    state = _typed(data, "state", str) or "beauftragt"
    r = ks.relay_create(acc, a, _typed(data, "title", str, required=True),
                        _typed(data, "wording", str, required=True),
                        assignee_label=_typed(data, "assignee", str), state=state)
    return r, ([{"task_event": "created", "actor_kind": a.kind, "actor_label": a.label}]
               if r["result"] == "created" else [])


async def _relay_write(acc: str, a: ks.Actor, fn, status: int = 200) -> JSONResponse:
    r = await asyncio.to_thread(fn)
    card = r["card"]
    evs = r.get("evs") or []
    if r["result"] not in ("same",):
        await _push_async(acc, card, evs, actor_key=a.key)
    log.info("kanban relay write nr=%s result=%s via=%s", card["nr"], r["result"], a.via)
    return _ok({"result": r["result"], "card": card}, status=status if r["result"] != "same" else 200)


@router.post(bridge_routes.RELAY_PATH + "/tasks")
async def relay_task_create(request: Request) -> JSONResponse:
    try:
        data = await _json(request)
        acc, a, _room = _relay_actor(request, data.pop("from", None))
        return await _relay_write(acc, a, lambda: _do_create(acc, a, data)[0], 201)
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post(bridge_routes.RELAY_PATH + "/tasks/{nr_raw}/points")
async def relay_task_point(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        data = await _json(request)
        acc, a, _room = _relay_actor(request, data.pop("from", None))
        text = _typed(data, "text", str, required=True)
        wording = _typed(data, "wording", str)
        return await _relay_write(acc, a, lambda: ks.relay_point(acc, a, nr, text, wording), 201)
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post(bridge_routes.RELAY_PATH + "/tasks/{nr_raw}/link")
async def relay_task_link(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        data = await _json(request)
        acc, a, _room = _relay_actor(request, data.pop("from", None))
        did = _typed(data, "decision", str, required=True)
        return await _relay_write(acc, a, lambda: ks.relay_link(acc, a, nr, did))
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.get(bridge_routes.RELAY_PATH + "/tasks")
async def relay_tasks(request: Request, scope: str = "mine") -> JSONResponse:
    try:
        acc, a, room = _relay_actor(request, request.query_params.get("from"))
        if scope == "all":   # Wächter-Sicht: ganzes Konto (nur eigene Agenten, RIGHTS relay_list)
            def _all_view() -> dict:
                ks.seen(acc, a.key, a.label, a.who()["kind"], room, owner_agent=a.owner_agent)
                return {"states": _states_short(), "cards": ks.relay_list(acc, a)}
            return _ok(await asyncio.to_thread(_all_view))
        return _ok(await asyncio.to_thread(_do_list, acc, a, scope, room))
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


@router.post(bridge_routes.RELAY_PATH + "/tasks/{nr_raw}/{op}")
async def relay_task_op(nr_raw: str, op: str, request: Request) -> JSONResponse:
    try:
        nr = _nr(nr_raw)
        data = await _json(request)
        acc, a, room = _relay_actor(request, data.pop("from", None))
        return await _run_op(acc, a, room, nr, op, data)
    except (ks.KanbanError, ApiError, HTTPException) as e:
        return _fail(e)


# ----- Hintergrund: verwaist -----------------------------------------------------------------

def _accounts() -> list[str]:
    with ks._ro() as c:
        return [r["account"] for r in c.execute("SELECT account FROM kanban_account")]


def orphan_sweep(now: float | None = None) -> float:
    """Ein Durchlauf über alle Konten: verwaiste Karten markieren und in laufende Calls pushen.
    Gibt die Sekunden bis zur nächsten möglichen Markierung zurück (frühestes letztes
    Lebenszeichen plus Frist), höchstens die Frist selbst."""
    now = time.time() if now is None else now
    limit = ks.stale_s()
    wait = min(limit, ks.orphan_s())   # spätestens alle ORPHAN_S wieder prüfen
    owner = ks.Actor("owner", "owner")
    for acc in _accounts():
        try:
            marked = ks.orphan_check(acc, now=now)
            seen_at = {a["key"]: a["last_seen"] for a in ks.known_agents(acc)}
            for card in ks.list_cards(acc, owner, "all"):
                if card["nr"] in {m["nr"] for m in marked}:
                    evs = [{"task_event": "orphaned", "actor_kind": "system", "actor_label": ""}]
                    push(acc, card, evs)
                    continue
                if "verwaist" in card["marks"] or "verworfen" in card["marks"] or card["closed"]:
                    continue
                if not (card["state"] == "in_arbeit" or (card["state"] == "beauftragt" and card["assignee"])):
                    continue
                k = (card.get("picked") or {}).get("by_key") or (card.get("assignee") or {}).get("key")
                last = seen_at.get(k, card["updated_at"])
                wait = min(wait, max(0.0, last + limit - now))
            if marked:
                log.info("kanban orphaned count=%s", len(marked))
        except Exception as e:  # noqa: BLE001 (ein Konto bricht nie den Lauf)
            log.warning("kanban orphan sweep: %s", type(e).__name__)
    return wait


async def orphan_loop() -> None:
    while True:
        try:
            wait = await asyncio.to_thread(orphan_sweep)
        except Exception as e:  # noqa: BLE001
            log.warning("kanban orphan loop: %s", type(e).__name__)
            wait = ks.orphan_s()
        await asyncio.sleep(max(1.0, wait + 1.0))

