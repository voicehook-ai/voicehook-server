"""Ziele je Konto: HTTP-API (Neue Oberfläche nach Zielen, Variante B; Speicher und Regeln in goals.py).

Konto-Inhaber (Konto-Anmeldung wie kanban_routes._owner):
  GET    /api/account/goals                 {ok, goals, projects, states}
  POST   /api/account/goals  {title, done_when?, project?}     anlegen (201; Dublette: 200 result same)
  PATCH  /api/account/goals/{nr}  {title?, done_when?, project?, state?}
  DELETE /api/account/goals/{nr}            Karten/Entscheidungen des Ziels stehen danach ohne Ziel
  POST   /api/account/goals/assign  {kind: card|decision, ref, goal: nr|null}
                                            Element umordnen (Mensch gewinnt, bleibt; null = ohne Ziel);
                                            eine Frage eines laufenden Calls: 409 in_call (dort per
                                            delta.goals assign, der Hub ändert sie sofort)
  PATCH  /api/account/goals/{nr}  {pinned: true|false}       Konto-Ziel anpinnen: Leitstern in jedem Call
Eigene Agenten (Auth wie /api/cli/tasks: Call-Token mit vh.owner_agent=1 oder Agenten-Schlüssel vhak_):
  GET    /api/cli/goals                     {ok, goals}
  POST   /api/cli/goals                     403 owner_only (Klick-Pflicht: Agenten schlagen nur vor, CLI
                                            `goal propose` -> decide-Karte über den Worker, operator.goal)
  PATCH  /api/cli/goals/{nr}                Titel/Fertig-Kriterium selbst angelegter Ziele (403 not_yours);
                                            state und pinned nur der Inhaber (403 owner_only)
Leitsterne des Calls (goals.for_room: Raum-Ziele vor angepinnten, nur offene, höchstens 3):
  GET    /api/bridge/goals?room=            {ok, room, goals, hint, levels}; Bridge-/MCP-Session, Call-Token,
                                            vhak_ (dann ?room= Pflicht) oder Konto-Anmeldung des Inhabers
  PUT    /api/bridge/goals?room=  {goals: [nr, ...]}   Raum-Ziele ersetzen (nur offene, höchstens 3)
  Fremde Agenten und Gäste: 403 (kanban_store.authorize). Jede Änderung: Ping vh.goals in die laufenden
  Räume (ohne Inhalt) -> Worker (Menschen, Delta), Bridge-Sessions (next-Ereignis goals), CLI.
Agenten von Gästen und andere Konten: 403 not_owner_agent (kanban_routes._cli_actor, goals.py Rechte).

Änderungen gehen als `delta.goals` {op: upsert | delete} in laufende Calls des Kontos, NUR an Menschen mit
signiertem vh.owner=1 dieses Kontos (destinationIdentities, nie Rundsendung). Keine Inhalte im Log: nur
Ziel-Nr, Weg, Anzahl.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import goals
from . import kanban_account as ka
from . import kanban_routes as kr
from . import kanban_store as ks

log = logging.getLogger("agent.goals.routes")
router = APIRouter()


def ping(room: str) -> bool:
    """Leitsterne geändert: Paket vh.goals ohne Inhalt an alle im Raum (Worker, Bridge, CLI lesen selbst)."""
    return bool(kr._send(room, goals.PING_TOPIC, {"v": 1}))


async def notify_sessions(room: str) -> int:
    """Bridge-/MCP-Sessions dieses Prozesses im Raum: Leitsterne neu lesen, bei Änderung next-Ereignis goals."""
    from . import bridge, bridge_routes  # noqa: PLC0415

    n = 0
    for s in [x for x in list(bridge.REGISTRY.sessions.values()) if x.room_name == room and not x.ended]:
        try:
            n += bool(await bridge_routes.goals_refresh(s))
        except Exception as e:  # noqa: BLE001
            log.warning("goals notify: %s", type(e).__name__)
    return n


def push(account: str, nr: int | None = None, *, deleted: int | None = None) -> int:
    """delta.goals an die Owner aller laufenden Calls des Kontos: ein Ziel (upsert), ein gelöschtes (delete)
    oder alle (reset), dazu der Leitstern-Ping vh.goals. -> Zahl gesendeter Pakete; Fehler brechen nie die
    Antwort."""
    sent = 0
    for room in kr._rooms(account):
        try:
            if ka.account_for_room(room) != account:
                continue
            ping(room)
            owners = kr._owner_humans(room, account)
            if not owners:
                continue
            if deleted is not None:
                pkgs = [goals.package_delete(deleted)]
            else:
                rows = goals.list_goals(account)
                if nr is not None:
                    pkgs = [goals.package_upsert(g) for g in rows if g["nr"] == nr]
                else:
                    pkgs = [goals.package_reset(rows)]
            for pkg in pkgs:
                sent += bool(kr._send(room, goals.TOPIC, pkg, owners))
        except Exception as e:  # noqa: BLE001
            log.warning("goals push: %s", type(e).__name__)
    return sent


async def _push(*a, **kw) -> None:
    try:
        await asyncio.to_thread(push, *a, **kw)
        for room in await asyncio.to_thread(kr._rooms, a[0]):
            await notify_sessions(room)
    except Exception as e:  # noqa: BLE001
        log.warning("goals push: %s", type(e).__name__)


def _create_args(data: dict) -> dict:
    return {"title": kr._typed(data, "title", str, required=True),
            "done_when": kr._typed(data, "done_when", str), "project": kr._typed(data, "project", str)}


def _update_fields(data: dict) -> dict:
    out: dict = {}
    for k in goals.FIELDS:
        if k in data:
            v = data[k]
            if k == "pinned":
                if not isinstance(v, bool):
                    raise kr.ApiError(400, "bad_request", k)
            elif v is not None and not isinstance(v, str):
                raise kr.ApiError(400, "bad_request", k)
            out[k] = v
    if not out:
        raise kr.ApiError(400, "bad_request", "title, done_when, project, state or pinned")
    return out


# ----- Konto-Inhaber ---------------------------------------------------------------------------

@router.get("/api/account/goals")
async def goals_list(request: Request) -> JSONResponse:
    try:
        acc, _me = kr._owner(request)
        return kr._ok({"goals": await asyncio.to_thread(goals.list_goals, acc), "projects": list(goals.PROJECTS),
                       "states": list(goals.STATES)})
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.post("/api/account/goals")
async def goals_create(request: Request) -> JSONResponse:
    try:
        acc, me = kr._owner(request)
        args = _create_args(await kr._json(request))
        r = await asyncio.to_thread(lambda: goals.create_goal(acc, actor=me, **args))
        if r["result"] == "created":
            await _push(acc, r["goal"]["nr"])
        return kr._ok(r, status=201 if r["result"] == "created" else 200)
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.post("/api/account/goals/assign")
async def goals_assign(request: Request) -> JSONResponse:
    try:
        acc, me = kr._owner(request)
        data = await kr._json(request)
        kind = kr._typed(data, "kind", str, required=True)
        goal = kr._typed(data, "goal", int)
        ref = data.get("ref")
        if kind == "decision":
            d = await asyncio.to_thread(ks.get_decision, acc, str(ref))
            if d is not None and d.get("room") and d["room"] in await asyncio.to_thread(kr._rooms, acc):
                raise kr.ApiError(409, "invalid_transition", "in_call")
        elif kind == "card" and (not isinstance(ref, int) or isinstance(ref, bool)):
            raise kr.ApiError(422, "invalid_value", "ref")
        r = await asyncio.to_thread(lambda: goals.assign(acc, kind, ref, goal, actor=me))
        if kind == "card" and r["changed"]:
            card = await asyncio.to_thread(ks.get_card, acc, ref)
            await kr._push_async(acc, card, [], actor_key=me.key)
        return kr._ok(r)
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.patch("/api/account/goals/{nr_raw}")
async def goals_patch(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = kr._nr(nr_raw)
        acc, me = kr._owner(request)
        fields = _update_fields(await kr._json(request))
        goal = await asyncio.to_thread(lambda: goals.update_goal(acc, nr, fields, actor=me))
        await _push(acc, nr)
        return kr._ok({"goal": goal})
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.delete("/api/account/goals/{nr_raw}")
async def goals_delete(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = kr._nr(nr_raw)
        acc, me = kr._owner(request)
        gone = await asyncio.to_thread(lambda: goals.delete_goal(acc, nr, actor=me))
        await _push(acc, deleted=nr)
        for cnr in gone["cards"]:
            with contextlib.suppress(ks.KanbanError):
                await kr._push_async(acc, await asyncio.to_thread(ks.get_card, acc, cnr), [], actor_key=me.key)
        return kr._ok({"deleted": nr, "cards": gone["cards"]})
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


# ----- Eigene Agenten --------------------------------------------------------------------------

@router.get("/api/cli/goals")
async def cli_goals(request: Request) -> JSONResponse:
    try:
        acc, _a, _room = kr._cli_actor(request)
        return kr._ok({"goals": await asyncio.to_thread(goals.list_goals, acc)})
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.post("/api/cli/goals")
async def cli_goals_create(request: Request) -> JSONResponse:
    try:
        acc, a, _room = kr._cli_actor(request)
        args = _create_args(await kr._json(request))
        r = await asyncio.to_thread(lambda: goals.create_goal(acc, actor=a, **args))
        if r["result"] == "created":
            await _push(acc, r["goal"]["nr"])
        return kr._ok(r, status=201 if r["result"] == "created" else 200)
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.patch("/api/cli/goals/{nr_raw}")
async def cli_goals_patch(nr_raw: str, request: Request) -> JSONResponse:
    try:
        nr = kr._nr(nr_raw)
        acc, a, _room = kr._cli_actor(request)
        fields = _update_fields(await kr._json(request))
        goal = await asyncio.to_thread(lambda: goals.update_goal(acc, nr, fields, actor=a))
        await _push(acc, nr)
        return kr._ok({"goal": goal})
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


# ----- Leitsterne des Calls --------------------------------------------------------------------

async def _leit_actor(request: Request) -> tuple[str, ks.Actor, str]:
    """(Konto, Actor, Raum): Agent (Bridge-/MCP-Session, Call-Token, vhak_) bzw. Konto-Anmeldung des Inhabers.
    Raum aus dem Token, sonst ?room= (muss dem Konto gehören, sonst 403 not_owner_agent)."""
    from . import bridge_routes  # noqa: PLC0415

    q = str(request.query_params.get("room") or "").strip()
    if bridge_routes._bearer(request):
        acc, a, room = kr._cli_actor(request)
    else:
        acc, a = kr._owner(request)
        room = None
    if q and room and q != room:
        raise ks.KanbanError(403, "not_owner_agent", "room")
    room = room or q
    if not room:
        raise kr.ApiError(400, "bad_request", "room")
    if await asyncio.to_thread(ka.account_for_room, room) != acc:
        raise ks.KanbanError(403, "not_owner_agent", "room")
    return acc, a, room


def _leit_body(room: str, split: tuple[list[dict], list[dict]]) -> dict:
    rows, omitted = split                     # omitted: über dem Deckel, mit Grund (keine stillen Caps)
    return {"room": room, "goals": rows, "omitted": omitted, "hint": goals.hint_line(rows),
            "levels": list(goals.levels())}


@router.get("/api/bridge/goals")
async def bridge_goals(request: Request) -> JSONResponse:
    try:
        acc, a, room = await _leit_actor(request)
        ks._allow(a, "goal_read")
        return kr._ok(_leit_body(room, await asyncio.to_thread(goals.for_room_split, acc, room)))
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


@router.put("/api/bridge/goals")
async def bridge_goals_put(request: Request) -> JSONResponse:
    try:
        acc, a, room = await _leit_actor(request)
        data = await kr._json(request)
        if "goals" not in data:
            raise kr.ApiError(400, "bad_request", "goals")
        await asyncio.to_thread(lambda: goals.set_room_goals(acc, room, data["goals"], actor=a))
        await asyncio.to_thread(ping, room)
        await notify_sessions(room)
        return kr._ok(_leit_body(room, await asyncio.to_thread(goals.for_room_split, acc, room)))
    except (ks.KanbanError, kr.ApiError, HTTPException) as e:
        return kr._fail(e)


async def mcp_goals(tok: str) -> dict:
    """MCP-Tool `goals` (nur lesen): Leitsterne des Calls dieser Session, wie GET /api/bridge/goals."""
    try:
        acc, a, room = kr._session_actor(tok)
        ks._allow(a, "goal_read")
        if not room:
            raise kr.ApiError(400, "bad_request", "room")
        return {"ok": True, **_leit_body(room, await asyncio.to_thread(goals.for_room_split, acc, room))}
    except (ks.KanbanError, kr.ApiError) as e:
        raise kr._http(e) from None
