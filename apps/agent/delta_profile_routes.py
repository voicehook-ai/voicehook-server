"""Routen des Delta-Profils je Konto (delta_profile.py, Karte XXXXXXXX, API v1 mit Ilka abgestimmt).

Inhaber (Login wie die Kontoseite):
  GET    /api/account/delta-profile
  PUT    /api/account/delta-profile/takt          {"stage"}
  POST   /api/account/delta-profile/rules         {"text", "kind"?: rule|dauer}
  PATCH  /api/account/delta-profile/rules/{id}    {"text"}
  DELETE /api/account/delta-profile/rules/{id}    (deaktivieren, Historie bleibt)
  PUT    /api/account/delta-profile/prompt        {"text"}
  POST   /api/account/delta-profile/pending/{id}/confirm | /reject
Eigene Agenten (Authorization: Bearer vhak_… oder vhdv_…, Etikett X-VH-Agent):
  POST   /api/account/delta-profile/pending       {"kind", "text"}
Optimistische Sperre: Header If-Match: <version>, sonst 409 version_conflict.
Fehler wie das Kanban: {"ok": false, "code", "error", "detail"}.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import delta_profile as dp

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def _err(code: int, error: str, detail: str = "") -> JSONResponse:
    return JSONResponse({"ok": False, "code": code, "error": error, "detail": detail}, status_code=code,
                        headers=NO_STORE)


def _ok(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, **data}, status_code=status, headers=NO_STORE)


def _owner(request: Request) -> str:
    from .account_routes import require_account  # noqa: PLC0415

    try:
        return require_account(request)
    except HTTPException as e:
        raise dp.ProfileError(e.status_code, "auth_missing" if e.status_code == 401 else "rate_limited") from None


def _owner_name(request: Request) -> str:
    return "owner"


def _if_match(request: Request) -> int | None:
    raw = (request.headers.get("if-match") or "").strip().strip('"')
    if not raw:
        return None
    if not raw.isdigit():
        raise dp.ProfileError(422, "invalid_value", "If-Match")
    return int(raw)


async def _json(request: Request) -> dict:
    from .account_routes import _body  # noqa: PLC0415

    try:
        data = await _body(request)
    except HTTPException as e:
        raise dp.ProfileError(e.status_code, "invalid_value", str(e.detail)) from None
    if not isinstance(data, dict):
        raise dp.ProfileError(422, "invalid_value", "object expected")
    return data


def _call(fn: Any) -> JSONResponse:
    try:
        return fn()
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)


@router.get("/api/account/delta-profile")
def api_get(request: Request) -> JSONResponse:
    return _call(lambda: _ok(dp.view(_owner(request))))


@router.put("/api/account/delta-profile/takt")
async def api_takt(request: Request) -> JSONResponse:
    try:
        acc, data = _owner(request), await _json(request)
        ver = dp.set_takt(acc, data.get("stage"), if_match=_if_match(request))
        return _ok({"version": ver, "takt": dp.view(acc)["takt"]})
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)


@router.post("/api/account/delta-profile/rules")
async def api_rule_add(request: Request) -> JSONResponse:
    try:
        acc, data = _owner(request), await _json(request)
        kind = str(data.get("kind") or "rule")
        if kind not in ("rule", "dauer"):
            raise dp.ProfileError(422, "invalid_value", "kind")
        ver, item = dp.add(acc, kind, data.get("text"), by=_owner_name(request), if_match=_if_match(request))
        return _ok({"version": ver, "rule": item}, 201)
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)


@router.patch("/api/account/delta-profile/rules/{iid}")
async def api_rule_edit(iid: str, request: Request) -> JSONResponse:
    try:
        acc, data = _owner(request), await _json(request)
        ver, item = dp.edit(acc, iid, data.get("text"), by=_owner_name(request), if_match=_if_match(request))
        return _ok({"version": ver, "rule": item})
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)


@router.delete("/api/account/delta-profile/rules/{iid}")
def api_rule_delete(iid: str, request: Request) -> JSONResponse:
    return _call(lambda: _ok({"version": dp.deactivate(_owner(request), iid, by=_owner_name(request),
                                                       if_match=_if_match(request))}))


@router.put("/api/account/delta-profile/prompt")
async def api_prompt(request: Request) -> JSONResponse:
    try:
        acc, data = _owner(request), await _json(request)
        ver, _item = dp.add(acc, "prompt", data.get("text"), by=_owner_name(request), if_match=_if_match(request))
        return _ok({"version": ver, "prompt_addendum": dp.view(acc)["prompt_addendum"]})
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)


@router.post("/api/account/delta-profile/pending/{pid}/confirm")
def api_confirm(pid: str, request: Request) -> JSONResponse:
    def run() -> JSONResponse:
        ver, item = dp.confirm(_owner(request), pid, by=_owner_name(request))
        return _ok({"version": ver, "rule": item})
    return _call(run)


@router.post("/api/account/delta-profile/pending/{pid}/reject")
def api_reject(pid: str, request: Request) -> JSONResponse:
    def run() -> JSONResponse:
        dp.reject(_owner(request), pid, by=_owner_name(request))
        return _ok({})
    return _call(run)


@router.post("/api/account/delta-profile/pending")
async def api_propose(request: Request) -> JSONResponse:
    """Vorschlag eines eigenen Agenten (vhak_ oder Rechner vhdv_ des Kontos). Nie direkt aktiv."""
    from . import agent_keys, bridge_routes  # noqa: PLC0415

    try:
        tok = bridge_routes._bearer(request)
        if not tok:
            raise dp.ProfileError(401, "auth_missing")
        is_key = getattr(agent_keys, "is_key", None)   # #896 (Geräte-Login) bringt vhdv_ dazu
        ok = is_key(tok) if callable(is_key) else tok.startswith(agent_keys.KEY_PREFIX)
        hit = agent_keys.lookup(tok) if ok else None
        if hit is None:
            raise dp.ProfileError(403, "not_owner", "agent key of this account required")
        acc, key_label = hit
        from . import style_routes  # noqa: PLC0415
        from .account_routes import ACCOUNT_LIMIT, ACCOUNT_WINDOW  # noqa: PLC0415

        if not style_routes._rate_ok(f"dprofile:{acc}", ACCOUNT_LIMIT, ACCOUNT_WINDOW):   # wie die Kontoroute
            raise dp.ProfileError(429, "rate_limited")
        label = " ".join((request.headers.get("x-vh-agent") or key_label or "").split())[:80] or key_label
        data = await _json(request)
        item = dp.propose(acc, str(data.get("kind") or "rule"), data.get("text"), by=label)
        return _ok({"pending": item}, 201)
    except dp.ProfileError as e:
        return _err(e.code, e.error, e.detail)
