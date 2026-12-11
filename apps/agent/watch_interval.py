"""Takt der Status-Updates des Watchers (Produktentscheidung 28.10.2026): die CLI betreibt je Rechner einen
Watcher, der Board und Activity jeder lokalen Session in diesem Takt aktualisiert. Der Call-Owner
stellt den Takt auf der Call-Seite ein (1, 5, 10 oder 15 Minuten, Standard 15 auf Seiten der CLI);
der Watcher liest ihn über GET /api/activity/relay/watch (Relay-Token).

Gespeichert je Raum (callstate-Teil "watch", stirbt mit dem Call) plus Speicher als Rückfall.
Browser-Routen (nur Raum-Owner, Konto = Ersteller wie server._is_room_owner):
  GET  /api/room/watch-interval?room=   {owner, interval_min}   Gäste: {owner: false, account: bool}, kein Wert
                                         (account = Raum gehört einem Konto, für den Gast-Hinweis „Anmelden“)
  POST /api/room/watch-interval         {room, interval_min}     403 für Nicht-Owner, 422 bei Wert
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import callstate

router = APIRouter()

ALLOWED = (1, 5, 10, 15)
PART = "watch"
_MEM: dict[str, int] = {}
_MEM_MAX = 2000


def valid(v: object) -> int:
    """Erlaubter Wert oder HTTPException 422 (bool zählt nicht als Zahl)."""
    if isinstance(v, bool) or not isinstance(v, int) or v not in ALLOWED:
        raise HTTPException(status_code=422, detail="interval_min: one of 1, 5, 10, 15")
    return v


def get(room: str) -> int | None:
    v = _MEM.get(room)
    if v is None:
        d = callstate.load(room, PART)
        v = d.get("interval_min") if isinstance(d, dict) else None
        if isinstance(v, int) and v in ALLOWED:
            _MEM[room] = v
        else:
            v = None
    return v


def put(room: str, v: int) -> None:
    if len(_MEM) > _MEM_MAX:
        _MEM.clear()
    _MEM[room] = v
    callstate.save(room, PART, {"interval_min": v})


def _owner(room: str, request: Request) -> bool:
    from . import server as srv  # noqa: PLC0415

    return bool(srv.is_valid_slug(room)) and srv._is_room_owner(room, request)


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _has_account(room: str) -> bool:
    """Gehört der Raum einem Konto (Ersteller angemeldet)? Für den Gast-Hinweis „Ist das dein Raum?
    Anmelden“ (Trello XXXXXXXX). Nur ja/nein, nie welches Konto."""
    from . import kanban_account  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415

    return bool(srv.is_valid_slug(room)) and bool(kanban_account.account_for_room(room))


@router.get("/api/room/watch-interval")
def watch_get(room: str, request: Request) -> JSONResponse:
    if not _owner(room, request):
        from . import server as srv  # noqa: PLC0415

        return _json({"owner": False, "account": _has_account(room)} if srv.is_valid_slug(room) else {"owner": False})
    return _json({"owner": True, "interval_min": get(room)})


@router.post("/api/room/watch-interval")
async def watch_set(request: Request) -> JSONResponse:
    try:
        body: Any = await request.json()
    except ValueError:
        raise HTTPException(status_code=422, detail="json body required") from None
    if not isinstance(body, dict) or not isinstance(body.get("room"), str):
        raise HTTPException(status_code=422, detail="room required")
    v = valid(body.get("interval_min"))
    room = body["room"]
    if not _owner(room, request):
        raise HTTPException(status_code=403, detail="owner only")
    put(room, v)
    return _json({"ok": True, "interval_min": v})
