"""Routen des Zuständigkeits-Rosters je Konto (roster.py, Karte XXXXXXXX).

Inhaber (Login wie die Kontoseite):
  GET  /api/account/roster                    -> {"roster": [...]}
  PUT  /api/account/roster/{name}  {"areas"}  -> Zuständigkeit pflegen (source owner)
Eigene Agenten (Authorization: Bearer vhak_… oder vhdv_…, Etikett X-VH-Agent):
  PUT  /api/account/roster/me      {"areas"}  -> eigene Zeile (Name aus X-VH-Agent bzw. Schlüssel-Etikett);
                                                 409 owner_set, wenn der Inhaber die Zeile gepflegt hat
Fehler wie das Kanban: {"ok": false, "code", "error", "detail"}.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import roster

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}
AREAS_MAX = 1500   # = delta_profile.TEXT_MAX (bestehende Grenze für Agenten-Kontext); darüber 422, nie gekürzt


def _err(code: int, error: str, detail: str = "") -> JSONResponse:
    return JSONResponse({"ok": False, "code": code, "error": error, "detail": detail}, status_code=code,
                        headers=NO_STORE)


def _ok(data: dict) -> JSONResponse:
    return JSONResponse({"ok": True, **data}, headers=NO_STORE)


async def _areas(request: Request) -> str:
    from .account_routes import _body  # noqa: PLC0415

    data = await _body(request)
    areas = " ".join(str((data or {}).get("areas") or "").split()) if isinstance(data, dict) else ""
    if not areas:
        raise HTTPException(status_code=422, detail="areas empty")
    if len(areas) > AREAS_MAX:
        raise HTTPException(status_code=422, detail=f"areas longer than {AREAS_MAX}")
    return areas


@router.get("/api/account/roster")
def api_roster(request: Request) -> JSONResponse:
    from .account_routes import require_account  # noqa: PLC0415

    return _ok({"roster": roster.rows(require_account(request))})


@router.put("/api/account/roster/me")
async def api_roster_me(request: Request) -> JSONResponse:
    from . import agent_keys, bridge_routes  # noqa: PLC0415

    tok = bridge_routes._bearer(request)
    is_key = getattr(agent_keys, "is_key", None)
    ok = bool(tok) and (is_key(tok) if callable(is_key) else tok.startswith(agent_keys.KEY_PREFIX))
    hit = agent_keys.lookup(tok) if ok else None
    if hit is None:
        return _err(403, "not_owner", "agent key of this account required")
    acc, key_label = hit
    label = " ".join((request.headers.get("x-vh-agent") or key_label or "").split())[:200]
    name = roster.split_label(label)[0]
    if not name:
        return _err(422, "invalid_value", "no agent name")
    try:
        areas = await _areas(request)
    except HTTPException as e:
        return _err(e.status_code, "invalid_value", str(e.detail))
    try:
        return _ok({"entry": roster.set_entry(acc, name, areas, source="agent", label=label)})
    except roster.OwnerSet:
        return _err(409, "owner_set", "the account owner set this row; ask the owner to change it")


@router.put("/api/account/roster/{name}")
async def api_roster_set(name: str, request: Request) -> JSONResponse:
    from .account_routes import require_account  # noqa: PLC0415

    acc = require_account(request)
    try:
        areas = await _areas(request)
    except HTTPException as e:
        return _err(e.status_code, "invalid_value", str(e.detail))
    try:
        return _ok({"entry": roster.set_entry(acc, name, areas, source="owner")})
    except ValueError as e:
        return _err(422, "invalid_value", str(e))
