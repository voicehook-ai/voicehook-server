"""Session-Liste des Session Watchers (Produktentscheidung 29.10.2026): die CLI meldet je Rechner alle lokalen
KI-Sessions (Name, Thema, zuletzt aktiv, Subagent-Zugehörigkeit, Schalter "Im Call"); der Call-Owner
sieht sie im Statusboard und schaltet Sessions in den Call oder heraus. Nur im Speicher (stirbt mit
Neustart, die CLI sendet die Liste erneut), begrenzt.

Relay-Routen (Bearer Relay-Token, v.label = Rechnername), Pfad RELAY_PATH + "/sessions":
  POST {"sessions": [{id, name, topic, last_active, parent, parent_name, on, in_call, agent}]}
       ersetzt die Liste von (Raum, Rechner); höchstens 80 Einträge, 422 bei Verstoß -> {ok, n}
  GET  -> {"picks": [{id, on, at}]}: Schalter, die die Seite seit dem letzten GET gesetzt hat, danach leer
Browser-Routen (nur Raum-Owner wie watch_interval, Header X-Wallet-Token):
  GET  /api/room/watch-sessions?room=   {owner: false} | {owner: true, machines: [{machine, at, sessions}]}
  POST /api/room/watch-sessions         {room, machine, id, on} -> {ok}; 403 Nicht-Owner, 422, 404
Dauerhaft am KONTO (kanban.sqlite, Tabelle session_pick): jede Wahl der Seite {machine, id, on, at}
je Konto des Raum-Erstellers, höchstens PICKS_PER_ACCOUNT, älteste fliegen raus. Maschine = Relay-Label
= Rechnername aus der Kopplung (device_routes: _relay_cred(s, dev["name"], ...)). Relay-GET liefert dazu
"saved": {id: on}; beim POST der CLI gilt die gespeicherte Wahl für `on` (Seite sieht sie sofort).
Es werden nie Gesprächsinhalte gespeichert oder geloggt, nur Namen/Themen der Sessions.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from . import activity as activity_mod
from . import bridge_routes
from .watch_interval import _json, _owner

router = APIRouter()
log = logging.getLogger("voicehook.watch_sessions")
TOPIC_SESSIONS = "delta.sessions"   # == participants.TOPIC_SESSIONS (Test hält beide gleich)
REPUBLISH_S = 60.0                  # unverändert trotzdem erneut senden (Worker-Neustart verliert den Stand)

MAX_SESSIONS = 80
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_ROOMS_MAX = 2000
_MACHINES_MAX = 20
_PICKS_MAX = 100

PICKS_PER_ACCOUNT = 500
_PICK_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_pick (
  account TEXT NOT NULL, machine TEXT NOT NULL, sid TEXT NOT NULL, on_ INTEGER NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (account, machine, sid));
"""


def _account(room: str) -> str | None:
    from . import kanban_account  # noqa: PLC0415

    return kanban_account.account_for_room(room)   # Ersteller-Konto des Raums, eine Quelle


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415  (gleiche Datei kanban.sqlite, 0600)

    c = ks.connect()
    c.executescript(_PICK_SCHEMA)
    return c


def save_pick(account: str | None, machine: str, sid: str, on: bool) -> bool:
    """Wahl am Konto merken (Upsert), älteste über PICKS_PER_ACCOUNT löschen. Fehler -> False, nie werfen."""
    if not account:
        return False
    try:
        c = _conn()
        try:
            c.execute("INSERT INTO session_pick(account, machine, sid, on_, at) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(account, machine, sid) DO UPDATE SET on_=excluded.on_, at=excluded.at",
                      (account, machine, sid, 1 if on else 0, time.time()))
            c.execute("DELETE FROM session_pick WHERE account = ? AND rowid NOT IN "
                      "(SELECT rowid FROM session_pick WHERE account = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
                      (account, account, PICKS_PER_ACCOUNT))
        finally:
            c.close()
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("session pick save: %s", type(e).__name__)
        return False


def saved_for(account: str | None, machine: str) -> dict[str, bool]:
    """Gespeicherte Wahl des Kontos für diesen Rechner: {id: on}. Lesefehler -> leer."""
    if not account:
        return {}
    try:
        c = _conn()
        try:
            rows = c.execute("SELECT sid, on_ FROM session_pick WHERE account = ? AND machine = ?", (account, machine)).fetchall()
        finally:
            c.close()
        return {r["sid"]: bool(r["on_"]) for r in rows}
    except Exception as e:  # noqa: BLE001
        log.warning("session pick read: %s", type(e).__name__)
        return {}


# Raum -> Rechner -> {"at": epoch, "sessions": [dict]}; begrenzt (älteste Räume zuerst raus)
_SESS: dict[str, dict[str, dict]] = {}
# Raum -> (zuletzt veröffentlichte Liste, Zeitpunkt), damit Delta nur bei Änderung neu informiert wird
_PUB: dict[str, tuple[list, float]] = {}
# (Raum, Rechner) -> {id: {"id", "on", "at"}} noch nicht von der CLI abgeholt
_PICKS: dict[tuple[str, str], dict[str, dict]] = {}


def _clean(v: str, n: int) -> str:
    return activity_mod.scrub(" ".join(v.split()))[:n]


class SessionIn(BaseModel):
    id: StrictStr
    name: StrictStr
    topic: StrictStr = ""
    last_active: StrictInt | StrictFloat | None = None
    parent: StrictStr | None = None
    parent_name: StrictStr = ""
    on: StrictBool = False
    in_call: StrictBool = False
    agent: StrictStr = ""
    project: StrictStr = ""   # Repo-Hauptname bzw. Ordner der Session (Subagenten erben), optional

    @field_validator("project")
    @classmethod
    def _project(cls, v: str) -> str:
        if len(v) > 40:
            raise ValueError("project: at most 40 characters")
        return v

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("id: 1-40 characters [A-Za-z0-9_-]")
        return v

    @field_validator("parent")
    @classmethod
    def _parent(cls, v: str | None) -> str | None:
        if v is not None and not ID_RE.match(v):
            raise ValueError("parent: session id or null")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not 1 <= len(v) <= 40:
            raise ValueError("name: 1-40 characters")
        return v

    @field_validator("topic")
    @classmethod
    def _topic(cls, v: str) -> str:
        if len(v) > 80:
            raise ValueError("topic: at most 80 characters")
        return v

    @field_validator("parent_name")
    @classmethod
    def _pname(cls, v: str) -> str:
        if len(v) > 40:
            raise ValueError("parent_name: at most 40 characters")
        return v

    @field_validator("agent")
    @classmethod
    def _agent(cls, v: str) -> str:
        if len(v) > 12:
            raise ValueError("agent: at most 12 characters")
        return v

    @field_validator("last_active")
    @classmethod
    def _la(cls, v: float | None) -> float | None:   
        if v is not None and not (0 <= v < 4e10):   # NaN/inf/negativ -> 422
            raise ValueError("last_active: epoch seconds or null")
        return v


class SessionsBody(BaseModel):
    sessions: list[SessionIn]

    @field_validator("sessions")
    @classmethod
    def _n(cls, v: list[SessionIn]) -> list[SessionIn]:
        if len(v) > MAX_SESSIONS:
            raise ValueError(f"sessions: at most {MAX_SESSIONS} entries")
        return v


def _entry(s: SessionIn) -> dict:
    return {
        "id": s.id, "name": _clean(s.name, 40), "topic": _clean(s.topic, 80),
        "last_active": s.last_active, "parent": s.parent, "parent_name": _clean(s.parent_name, 40),
        "on": s.on, "in_call": s.in_call, "agent": _clean(s.agent, 12),
        "project": _clean(s.project, 40),
    }


def put(room: str, machine: str, sessions: list[dict]) -> None:
    """Liste von (Raum, Rechner) ersetzen. Noch nicht abgeholte Schalter der Seite gelten weiter
    (sonst springt der Schalter bis zum nächsten CLI-Takt zurück)."""
    pend = _PICKS.get((room, machine)) or {}
    for e in sessions:
        p = pend.get(e["id"])
        if p is not None:
            e["on"] = p["on"]
    d = _SESS.pop(room, None) or {}
    _SESS[room] = d
    d[machine] = {"at": time.time(), "sessions": sessions}
    while len(d) > _MACHINES_MAX:
        d.pop(next(iter(d)))
    while len(_SESS) > _ROOMS_MAX:
        old = next(iter(_SESS))
        _SESS.pop(old)
        _PUB.pop(old, None)
        for k in [k for k in _PICKS if k[0] == old]:
            _PICKS.pop(k, None)


def machines(room: str) -> list[dict]:
    return [{"machine": m, "at": d["at"], "sessions": d["sessions"]} for m, d in (_SESS.get(room) or {}).items()]


def in_call(room: str) -> list[tuple[str, str]]:
    """(Name, Thema) aller Sessions mit in_call über alle Rechner des Raums (Delta-Kontext)."""
    out: list[tuple[str, str]] = []
    for d in (_SESS.get(room) or {}).values():
        out += [(e["name"], e["topic"]) for e in d["sessions"] if e.get("in_call")]
    return out


async def publish_in_call(room: str, *, force: bool = False) -> bool:
    """Sessions im Call an den Delta-Worker (anderer Prozess) per SendData `delta.sessions`, nur bei
    Änderung oder nach REPUBLISH_S. Fehler bleiben still (nächster Takt der CLI versucht es erneut)."""
    cur = [list(x) for x in in_call(room)]
    last = _PUB.get(room)
    now = time.monotonic()
    if not force and last is not None and last[0] == cur and now - last[1] < REPUBLISH_S:
        return False
    if last is None and not cur:
        return False   # nie Sessions im Call gewesen: nichts zu melden
    try:
        ok = await asyncio.to_thread(bridge_routes.lk_send_data, room, TOPIC_SESSIONS,
                                     {"sessions": [{"name": n, "topic": t} for n, t in cur]})
    except Exception as e:  # noqa: BLE001
        log.warning("sessions publish room=%s: %s", room, type(e).__name__)
        return False
    if ok:
        _PUB[room] = (cur, now)
        while len(_PUB) > _ROOMS_MAX:
            _PUB.pop(next(iter(_PUB)))
    return bool(ok)


def queue_pick(room: str, machine: str, sid: str, on: bool) -> bool:
    d = (_SESS.get(room) or {}).get(machine)
    e = next((x for x in d["sessions"] if x["id"] == sid), None) if d else None
    if e is None:
        return False
    e["on"] = on
    q = _PICKS.setdefault((room, machine), {})
    q.pop(sid, None)
    q[sid] = {"id": sid, "on": on, "at": time.time()}
    while len(q) > _PICKS_MAX:
        q.pop(next(iter(q)))
    return True


def take_picks(room: str, machine: str) -> list[dict]:
    return list((_PICKS.pop((room, machine), None) or {}).values())


# ----- Relay (CLI) -----------------------------------------------------------------------------

@router.post(bridge_routes.RELAY_PATH + "/sessions")
async def relay_sessions_put(request: Request) -> dict:
    s, v, _key = bridge_routes.relay_owner(bridge_routes._bearer(request))
    try:
        raw: Any = await request.json()
    except ValueError:
        raise HTTPException(status_code=422, detail="json body required") from None
    try:
        body = SessionsBody.model_validate(raw)
    except ValidationError as e:
        msg = "; ".join(f"{'.'.join(str(x) for x in er['loc'])}: {er['msg']}" for er in e.errors()[:3])
        raise HTTPException(status_code=422, detail=activity_mod.scrub(msg)[:300]) from None
    entries = [_entry(x) for x in body.sessions]
    saved = await asyncio.to_thread(lambda: saved_for(_account(s.room_name), v.label))
    for e in entries:   # gespeicherte Wahl des Kontos gilt (die CLI wendet sie ebenfalls an)
        if e["id"] in saved:
            e["on"] = saved[e["id"]]
    put(s.room_name, v.label, entries)
    await publish_in_call(s.room_name)
    return {"ok": True, "n": len(entries)}


@router.get(bridge_routes.RELAY_PATH + "/sessions")
async def relay_sessions_picks(request: Request) -> dict:
    s, v, _key = bridge_routes.relay_owner(bridge_routes._bearer(request))
    saved = await asyncio.to_thread(lambda: saved_for(_account(s.room_name), v.label))
    return {"picks": take_picks(s.room_name, v.label), "saved": saved}


# ----- Browser (Owner) -------------------------------------------------------------------------

@router.get("/api/room/watch-sessions")
def sessions_get(room: str, request: Request) -> JSONResponse:
    if not _owner(room, request):
        return _json({"owner": False})
    return _json({"owner": True, "machines": machines(room)})


@router.post("/api/room/watch-sessions")
async def sessions_pick(request: Request) -> JSONResponse:
    try:
        body: Any = await request.json()
    except ValueError:
        raise HTTPException(status_code=422, detail="json body required") from None
    if (not isinstance(body, dict) or not isinstance(body.get("room"), str)
            or not isinstance(body.get("machine"), str) or not isinstance(body.get("id"), str)
            or not isinstance(body.get("on"), bool)):
        raise HTTPException(status_code=422, detail="room, machine, id (strings) and on (bool) required")
    room = body["room"]
    if not _owner(room, request):
        raise HTTPException(status_code=403, detail="owner only")
    if not queue_pick(room, body["machine"], body["id"], body["on"]):
        raise HTTPException(status_code=404, detail="unknown machine or session")
    await asyncio.to_thread(save_pick, _account(room), body["machine"], body["id"], body["on"])
    return _json({"ok": True})
